"""Run lead-requested tasks through the worker routing ladder."""
import asyncio
import contextlib
import os
import uuid
from typing import Awaitable, Callable, Optional

from apps.server.app.graph import _run_worker, attribute
from packages.governance.secrets import mask as mask_secrets
from packages.governance.subagent_scope import Scope
from packages.observability.metrics import record_failover
from packages.orchestrator.activity import (
    ActivityTracker,
    IdleTimeout,
    WallTimeout,
    idle_timeout_seconds,
    supervise,
    wall_timeout_seconds,
)
from packages.orchestrator import context as shared_context
from packages.orchestrator import timeline as timeline_blocks
from packages.orchestrator import worktrees
from packages.orchestrator.breaker import (
    is_auth_failure,
    is_usage_limit,
)
from packages.orchestrator.cooldown import label_for, shared as shared_cooldowns, usable
from packages.orchestrator.routing import WORKER, decide, load_routing_table


# Return immediately by default. A configured positive wait remains useful for
# clients that explicitly want to wait on an existing task id.
_DEFAULT_WAIT_SECONDS = 0.0


def default_wait_seconds() -> float:
    try:
        return max(0.0, float(os.environ.get("ANA_DELEGATE_WAIT_SECONDS",
                                             _DEFAULT_WAIT_SECONDS)))
    except ValueError:
        return _DEFAULT_WAIT_SECONDS


class DelegationManager:
    """One detached worker per request, with a stable id for inspection."""

    def __init__(self, active: set[asyncio.Task], wait_seconds: float | None = None):
        self.active = active
        self.wait_seconds = default_wait_seconds() if wait_seconds is None else wait_seconds
        self.by_id: dict[str, asyncio.Task] = {}
        self.by_request: dict[tuple[int, str, str, str, str], str] = {}
        self.on_complete: Optional[Callable[[str, dict], Awaitable[None]]] = None

    async def request(
        self, generation: int, title: str, prompt: str,
        spawn: Callable[[], Awaitable[dict]], task_id: str = "",
        name: str = "", branch_name: str = "",
    ) -> dict:
        if task_id:
            task = self.by_id.get(task_id)
            if task is None:
                return {"status": "error", "error": "알 수 없는 하위 작업 ID입니다."}
        else:
            key = (generation, title, prompt, name, branch_name)
            task_id = self.by_request.get(key) or uuid.uuid4().hex
            task = self.by_id.get(task_id)
            if task is None:
                task = asyncio.create_task(spawn(), name=f"delegate:{task_id}")
                self.by_request[key] = task_id
                self.by_id[task_id] = task
                self.active.add(task)
                task.add_done_callback(self.active.discard)
                if self.on_complete is not None:
                    async def report_finished() -> None:
                        try:
                            result = await task
                        except asyncio.CancelledError:
                            result = {"status": "error", "error": "하위 작업이 중지됐습니다."}
                        except Exception as exc:
                            result = {"status": "error", "error": str(exc)}
                        await self.on_complete(task_id, result)
                    notification = asyncio.create_task(report_finished())
                    self.active.add(notification)
                    notification.add_done_callback(self.active.discard)
        if self.wait_seconds <= 0 and not task.done():
            return {"status": "running", "task_id": task_id}
        try:
            result = await asyncio.wait_for(asyncio.shield(task), self.wait_seconds)
        except asyncio.TimeoutError:
            return {"status": "running", "task_id": task_id}
        except asyncio.CancelledError:
            if not task.cancelled():
                raise
            return {"status": "error", "task_id": task_id, "error": "하위 작업이 중지됐습니다."}
        except Exception as exc:
            return {"status": "error", "task_id": task_id, "error": str(exc)}
        return {**result, "task_id": task_id}


async def run_routed_task(
    title: str,
    prompt: str,
    *,
    worker_factory: Callable,
    workspace_dir: str,
    usage_tracker,
    native_agents: dict,
    send: Callable[[dict], Awaitable[None]],
    secrets: list | None = None,
    activity: Optional[ActivityTracker] = None,
    thread_id: str = "",
    origin_client_id: str = "",
    create_task_branch: Optional[Callable[[str], Awaitable[object]]] = None,
    save_branch_turn: Optional[Callable[[object, str, str, dict], Awaitable[None]]] = None,
    finish_task_branch: Optional[Callable[[object, str, dict], Awaitable[dict]]] = None,
    branch_send: Optional[Callable[[str, dict], Awaitable[None]]] = None,
    name: str = "",
    branch_name: str = "",
) -> dict:
    agent_id = f"routed:{uuid.uuid4().hex[:12]}"
    original_prompt = prompt
    # A delegated worker has no plan, so it has no plan-level context — but the
    # workspace's own notes are about the repository, not about one turn, and
    # they are exactly what stops this worker re-reading what an earlier one
    # already worked out (packages/orchestrator/context.py).
    prompt = shared_context.attach(
        prompt,
        shared_context.render(None, workspace_dir, remembered=shared_context.recall(workspace_dir)),
    )
    selected = decide(None, role=WORKER, usage=usage_tracker.snapshot())
    rungs = load_routing_table().rungs_for(WORKER)
    selected_index = next((i for i, rung in enumerate(rungs)
                           if (rung.agent, rung.model) == (selected.agent, selected.model)), 0)
    # A rung that just refused for lack of capacity is skipped rather than
    # asked again per task: one spent 5-hour window used to be rediscovered by
    # every worker that followed (packages/orchestrator/cooldown.py).
    routes = usable(rungs[selected_index:])
    cooldowns = shared_cooldowns()
    task = {"id": f"native:{agent_id}", "title": title, "agent": selected.agent,
            "model": selected.model, "status": "running", "output": "",
            "prompt": mask_secrets(original_prompt, secrets or []),
            "tools": [], "blocks": [], "turn_client_id": origin_client_id}
    native_agents[agent_id] = task

    async def announce() -> None:
        frame = {"type": "subagent", "text": "", "session_id": None,
                    "is_error": task["status"] == "error",
                    "agent": task["agent"], "task": dict(task)}
        await send(frame)
        if branch_send is not None and task.get("workspace_id"):
            await branch_send(task["workspace_id"], frame)

    # The card should exist while the worker's worktree is being prepared,
    # not only after its CLI has started or completed.
    await announce()

    if create_task_branch is not None:
        try:
            branch = (await create_task_branch(name or title, branch_name)
                      if branch_name else await create_task_branch(name or title))
        except Exception as exc:
            error = mask_secrets(str(exc), secrets or [])
            task.update(status="error", error=error)
            await announce()
            return {"status": "error", "error": f"작업 브랜치를 만들지 못했습니다: {error}"}
        task.update(branch=branch.branch, workspace_id=branch.id, workspace_path=branch.path)
        if branch_send is not None:
            await branch_send(branch.id, {"type": "prompt", "text": mask_secrets(original_prompt, secrets or []), "agent": selected.agent})
        await announce()
        try:
            result = await _run_ladder(
                routes, task, prompt, branch.path,
                worker_factory=worker_factory, usage_tracker=usage_tracker,
                announce=announce, secrets=secrets, activity=activity,
                agent_id=agent_id, cooldowns=cooldowns,
            )
        except asyncio.CancelledError:
            task.update(status="error", error="작업이 취소되었습니다.")
            result = {"status": "error", "error": task["error"], "output": _text_so_far(task)}
            with contextlib.suppress(Exception):
                await announce()
                if branch_send is not None:
                    await branch_send(branch.id, {"type": "error", "text": task["error"],
                                                  "is_error": True})
            raise
        except Exception as exc:
            error = mask_secrets(str(exc), secrets or [])
            task.update(status="error", error=error)
            result = {"status": "error", "error": error, "output": _text_so_far(task)}
        finally:
            if save_branch_turn is not None:
                try:
                    await save_branch_turn(branch, original_prompt,
                                           task.get("output") or _text_so_far(task), task)
                except Exception as exc:
                    task["history_error"] = mask_secrets(str(exc), secrets or [])
        if result["status"] == "done" and finish_task_branch is not None:
            try:
                finish = await finish_task_branch(branch, title, task)
            except Exception as exc:
                finish = {"status": "failed", "detail": str(exc)}
            task["merge"] = finish
            if finish["status"] not in ("merged", "empty"):
                result["status"] = "error"
                result["error"] = f"작업 병합 실패: {finish.get('detail') or finish['status']}"
                task.update(status="error", error=result["error"])
        notice = f"[ANA] 작업 브랜치: {branch.branch} (워크스페이스: {branch.id})."
        merge_status = (task.get("merge") or {}).get("status")
        if merge_status == "empty":
            notice += " 변경 사항이 없습니다."
        elif merge_status == "merged":
            notice += " 원래 워크스페이스에 병합했습니다."
        else:
            notice += " 브랜치를 보존했습니다."
        result["output"] = f"{result.get('output') or ''}\n\n{notice}".strip()
        if task.get("history_error"):
            result["output"] += f"\n브랜치 대화 기록 저장 실패: {task['history_error']}"
        task["output"] = result["output"]
        await announce()
        if branch_send is not None:
            await branch_send(branch.id, {"type": "result" if result["status"] == "done" else "error",
                                          "text": result["output"], "is_error": result["status"] != "done"})
        result["workspace_path"] = branch.path
        result["workspace_id"] = branch.id
        return result

    # Same isolation a planned worker gets (apps/server/app/graph.py): its own
    # git worktree on its own branch, merged back when it finishes. Until now a
    # delegated worker edited the session workspace directly, so it and the lead
    # — which keeps working while it waits on the tool result — wrote to one
    # directory and one git index.
    tree = (
        await worktrees.create(workspace_dir, agent_id, thread_id=thread_id)
        if workspace_dir
        else None
    )
    cwd = tree.path if tree is not None else workspace_dir
    try:
        result = await _run_ladder(
            routes, task, prompt, cwd,
            worker_factory=worker_factory, usage_tracker=usage_tracker,
            announce=announce, secrets=secrets, activity=activity,
            agent_id=agent_id, cooldowns=cooldowns,
        )
    finally:
        if tree is not None:
            # In `finally`, like the fan-out's: a worker that raised, or a turn
            # the user cancelled, would otherwise leave its checkout and its
            # branch behind in the workspace.
            merged = await _merge_back(tree, title, workspace_dir)
            with contextlib.suppress(Exception):
                await worktrees.remove(tree, keep_branch=not merged.merged)
    if tree is not None:
        _report_merge(task, result, merged)
        await announce()
    return result


async def _merge_back(tree, title: str, workspace_dir: str) -> worktrees.MergeResult:
    try:
        return await worktrees.merge(
            tree,
            f"ANA delegate: {title}",
            # Per workspace: the lead's own fan-out merges into the same index.
            lock=worktrees.merge_lock_for(workspace_dir or "."),
        )
    except Exception as exc:  # noqa: BLE001 - reported, not swallowed: the work
        # is still on its branch and whoever reads the result has to be told
        # which one.
        return worktrees.MergeResult(
            merged=False, reason=f"병합을 실행하지 못함: {exc}", branch=tree.branch
        )


def _report_merge(task: dict, result: dict, merged: worktrees.MergeResult) -> None:
    """Puts the merge outcome where the lead will actually read it.

    The delegate tool hands the lead one string (packages/mcp/servers/delegate.py),
    so a conflict that only lands in the task record is a conflict the lead never
    hears about — and it would then answer the user as though the work had been
    applied."""
    task["merge"] = {
        "merged": merged.merged, "empty": merged.empty,
        "branch": merged.branch, "reason": merged.reason,
    }
    if merged.merged:
        return
    notice = (
        f"[ANA] 이 작업의 변경은 병합되지 못했습니다. 작업 내용은 "
        f"{merged.branch} 브랜치에 있습니다: {merged.reason}"
    )
    result["output"] = f"{result.get('output') or ''}\n\n{notice}".strip()
    task["output"] = result["output"]


async def _run_ladder(
    routes, task: dict, prompt: str, cwd: str, *, worker_factory, usage_tracker,
    announce, secrets, activity, agent_id: str, cooldowns,
) -> dict:
    """Runs one delegated task down the worker ladder, in `cwd`.

    Split out so the caller's `finally` can always merge and remove the
    worktree — the same shape `_work_the_task` has in the fan-out."""
    for index, route in enumerate(routes):
        task.update(agent=route.agent, model=route.model, status="running", output="",
                    blocks=[], session_id=None)
        await announce()
        idle_for = 0.0
        ran_for = 0.0
        run = None
        try:
            adapter = worker_factory(route.agent, route.model, route.effort, Scope(), cwd)
            attribute(adapter, agent_id)
            if activity is not None:
                activity.start(agent_id)
            async def report_text(text: str) -> None:
                timeline_blocks.append_text(task.setdefault("blocks", []),
                                            mask_secrets(text, secrets or []))
                await announce()
            async def report_tool(tool: dict) -> None:
                def masked(value):
                    if isinstance(value, str):
                        return mask_secrets(value, secrets or [])
                    if isinstance(value, list):
                        return [masked(item) for item in value]
                    if isinstance(value, dict):
                        return {key: masked(item) for key, item in value.items()}
                    return value
                timeline_blocks.append_tool(task.setdefault("blocks", []), masked(tool))
                await announce()
            # Watched rather than timed: the lead used to wait a fixed 30
            # minutes on this call, which cut working workers off mid-task and
            # waited the full half hour on ones that had already died quietly.
            run = await supervise(
                _run_worker(
                    adapter,
                    prompt,
                    # Streamed to the card as it arrives, so the worker's own
                    # narration is visible while it works and survives a run
                    # that never reaches a result.
                    on_text=report_text,
                    on_tool=report_tool,
                    tracker=activity,
                    key=agent_id,
                ),
                tracker=activity,
                key=agent_id,
                idle_timeout=idle_timeout_seconds(),
                wall_timeout=wall_timeout_seconds(),
            )
            error = run.error or ""
            output = run.output or ""
            failed = run.failed
            usage_tracker.record_tokens(route.agent, run.tokens, usd=float(run.cost_usd or 0.0))
        except IdleTimeout as idle:
            idle_for = idle.idle_for
            error, output, failed = (
                f"하위 에이전트가 {idle.idle_for:.0f}초 동안 아무 활동이 없어 중단했습니다.",
                _text_so_far(task),
                True,
            )
        except WallTimeout as wall:
            ran_for = wall.ran_for
            error, output, failed = (
                f"하위 에이전트가 {wall.ran_for:.0f}초 제한을 넘겨 중단했습니다.",
                _text_so_far(task),
                True,
            )
        except Exception as exc:  # A worker failure can still move to the next rung.
            error, output, failed = str(exc), _text_so_far(task), True
        finally:
            if activity is not None:
                activity.forget(agent_id)
        error = mask_secrets(error, secrets or [])
        output = mask_secrets(output, secrets or [])
        if run is not None and run.session_id:
            task["session_id"] = run.session_id
        if not failed:
            task.update(status="done", output=output, model=run.model or route.model)
            await announce()
            return {"status": "done", "output": output, "agent": route.agent}
        combined = f"{error}\n{output}"
        if is_usage_limit(combined) or is_auth_failure(combined):
            # About the account, not this task: the next worker should start one
            # rung further down instead of finding out the same way.
            cooldowns.trip(label_for(route.agent, route.model), reason=error[:200])
        # A CLI error goes to the next rung whatever its reason. A timeout does
        # not: the worker may already have committed, and a second model
        # redoing the task from scratch would apply it twice.
        if index + 1 < len(routes) and not (idle_for or ran_for):
            next_route = routes[index + 1]
            record_failover(f"{route.agent}/{route.model}",
                            f"{next_route.agent}/{next_route.model}")
            continue
        # A worker that was given up on usually left work behind — the first one
        # ANA cut off had already committed — so whatever it did say goes back to
        # the lead with the reason. Reporting only "failed" is what made the lead
        # redo the work by hand.
        task.update(
            status="timeout" if (idle_for or ran_for) else "error",
            output=output,
            error=error or "하위 작업을 완료하지 못했습니다.",
        )
        await announce()
        return {
            "status": "error",
            "error": error or task["error"],
            "output": output,
        }
    task.update(status="error", error="사용 가능한 하위 에이전트가 없습니다.")
    await announce()
    return {"status": "error", "error": task["error"]}


def _text_so_far(task: dict) -> str:
    return "".join(
        block.get("text", "")
        for block in task.get("blocks") or []
        if block.get("kind") == "text"
    )
