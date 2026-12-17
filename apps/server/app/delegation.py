"""Run lead-requested tasks through the shared routing table."""
import asyncio
import contextlib
import json
import os
import uuid
from pathlib import Path
from typing import Awaitable, Callable, Optional

from apps.server.app.graph import _run_worker, attribute
from packages.governance.secrets import mask as mask_secrets
from packages.governance.atomic import write_text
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
from packages.orchestrator import branches, verification
from packages.orchestrator.planner import max_concurrency
from packages.orchestrator import context as shared_context
from packages.orchestrator import timeline as timeline_blocks
from packages.orchestrator import worktrees
from packages.orchestrator.breaker import (
    is_auth_failure,
    is_usage_limit,
)
from packages.orchestrator.cooldown import label_for, shared as shared_cooldowns, usable
from packages.orchestrator.routing import load_routing_table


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
        self.capacity = max_concurrency()
        self.condition = asyncio.Condition()
        self.waiting: dict[str, int] = {}
        self.priorities: dict[str, int] = {}
        self.running = 0
        self.by_id: dict[str, asyncio.Task] = {}
        self.by_request: dict[tuple[int, str, str, str, str, str, str], str] = {}
        self.on_complete: Optional[Callable[[str, dict], Awaitable[None]]] = None

    async def request(
        self, generation: int, title: str, prompt: str,
        spawn: Callable[[], Awaitable[dict]], task_id: str = "",
        name: str = "", branch_name: str = "", tier: str = "", verify: str = "",
        *, new_task_id: str = "", needs: tuple[str, ...] = (), priority: int = 0,
    ) -> dict:
        if task_id:
            task = self.by_id.get(task_id)
            if task is None:
                return {"status": "error", "error": "알 수 없는 하위 작업 ID입니다."}
        else:
            key = (generation, title, prompt, name, branch_name, tier, verify)
            task_id = self.by_request.get(key) or new_task_id or uuid.uuid4().hex
            task = self.by_id.get(task_id)
            if task is None:
                self.priorities[task_id] = priority
                async def run_limited():
                    acquired = False
                    try:
                        for need in needs:
                            dependency = self.by_id.get(need)
                            if dependency is None:
                                raise ValueError(f"알 수 없는 선행 작업: {need}")
                            result = await asyncio.shield(dependency)
                            if result.get("status") != "done":
                                raise ValueError(f"선행 작업 실패: {need}")
                        async with self.condition:
                            self.waiting[task_id] = self.priorities[task_id]
                            await self.condition.wait_for(lambda: (
                                self.running < self.capacity and
                                task_id == min(self.waiting, key=self.waiting.get)
                            ))
                            self.waiting.pop(task_id)
                            self.running += 1
                            acquired = True
                        return await spawn()
                    finally:
                        async with self.condition:
                            self.waiting.pop(task_id, None)
                            if acquired:
                                self.running -= 1
                            self.condition.notify_all()
                task = asyncio.create_task(run_limited(), name=f"delegate:{task_id}")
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


    async def prioritize(self, task_id: str, priority: int) -> None:
        async with self.condition:
            self.priorities[task_id] = priority
            if task_id in self.waiting:
                self.waiting[task_id] = priority
            self.condition.notify_all()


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
    prepare_task_branch: Optional[Callable[[object, str, dict], Awaitable[dict]]] = None,
    branch_send: Optional[Callable[[str, dict], Awaitable[None]]] = None,
    name: str = "",
    branch_name: str = "",
    parent_tier: str = "",
    tier: str = "",
    parent_agent: str = "",
    parent_model: Optional[str] = None,
    parent_effort: Optional[str] = None,
    verify: str = "",
    task_id: str = "",
    control=None,
    project_context: str = "",
    upstream: tuple[dict, ...] = (),
) -> dict:
    agent_id = f"routed:{task_id or uuid.uuid4().hex[:12]}"
    original_prompt = prompt
    context_snapshot = project_context() if callable(project_context) else project_context
    if context_snapshot:
        prompt = f"{context_snapshot}\n\n[YOUR TASK]\n{prompt}"

    def current_verifier():
        return verify() if callable(verify) else verify

    async def run_checked(routes, task, instruction, cwd, **kwargs):
        attempt = 0
        applied_revision = 0
        resume = None
        while True:
            revision = control.revision if control is not None else 1
            if control is not None:
                control.changed.clear()
                if control.instruction and applied_revision != revision:
                    instruction = (
                        f"[REVISED REQUIREMENTS v{revision}]\n{control.instruction}\n"
                        "Inspect the existing branch and preserve completed work. "
                        "Continue only the remaining work for these requirements.\n"
                        + (project_context() if callable(project_context) else project_context)
                    )
            applied_revision = revision
            task["revision"] = revision
            worker = asyncio.create_task(_run_ladder(routes, task, instruction, cwd, resume=resume, **kwargs))
            changed = asyncio.create_task(control.changed.wait()) if control is not None else None
            try:
                if changed is not None:
                    await asyncio.wait((worker, changed), return_when=asyncio.FIRST_COMPLETED)
                    if control.revision != revision:
                        worker.cancel()
                        await asyncio.gather(worker, return_exceptions=True)
                        resume = (task.get("agent"), task.get("model"), task.get("session_id"))
                        attempt = 0
                        continue
                result = await worker
            finally:
                if changed is not None:
                    changed.cancel()
                    await asyncio.gather(changed, return_exceptions=True)
                if not worker.done():
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)
            if control is not None:
                result["revision"] = task["revision"] = revision
            command = current_verifier()
            if result["status"] != "done" or not command:
                return result
            check = await verification.verify(command, cwd)
            if control is not None and control.revision != revision:
                attempt = 0
                continue
            evidence = {key: mask_secrets(value, secrets or []) if isinstance(value, str) else value
                        for key, value in check.as_dict().items()}
            task["verification"] = result["verification"] = evidence
            if check.ran and check.passed:
                return result
            if not check.failed or not check.retryable or attempt >= verification.max_retries():
                result.update(status="error", error=evidence["reason"] or evidence["output"] or "검증 실패")
                task.update(status="error", error=result["error"])
                return result
            attempt += 1
            resume = (task.get("agent"), task.get("model"), task.get("session_id"))
            instruction = verification.retry_prompt(instruction, check)

    # A delegated worker has no plan, so it has no plan-level context — but the
    # workspace's own notes are about the repository, not about one turn, and
    # they are exactly what stops this worker re-reading what an earlier one
    # already worked out (packages/orchestrator/context.py).
    prompt = shared_context.attach(
        prompt,
        shared_context.render(None, workspace_dir, remembered=shared_context.recall(workspace_dir)),
    )
    try:
        target_tier, candidates = load_routing_table().delegation_routes(
            parent_tier=parent_tier, override=tier, usage=usage_tracker.snapshot(),
            parent_agent=parent_agent, parent_model=parent_model, parent_effort=parent_effort,
        )
    except ValueError as exc:
        return {"status": "error", "error": str(exc)}
    routes = usable(candidates)
    if not routes:
        return {"status": "error", "error": f"「{target_tier or '기본 자동'}」에서 사용할 수 있는 하위 에이전트가 없습니다."}
    selected = routes[0]
    cooldowns = shared_cooldowns()
    task = {"id": f"native:{agent_id}", "title": title, "agent": selected.agent,
            "model": selected.model, "tier": selected.tier, "status": "running", "output": "",
            "prompt": mask_secrets(original_prompt, secrets or []),
            "tools": [], "blocks": [], "turn_client_id": origin_client_id,
            "runtime_id": agent_id}
    native_agents[agent_id] = task
    timing = None

    async def announce() -> None:
        if timing is not None and timing.duration_ms is None and task["status"] != "running":
            # A CLI rung can finish before verification or a retry does.
            return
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
        for dependency in upstream:
            commit = dependency.get("commit")
            if commit:
                code, output = await worktrees.git(*worktrees.IDENTITY, "merge", "--no-edit", commit, cwd=branch.path)
                if code:
                    await worktrees.git("merge", "--abort", cwd=branch.path)
                    result = {"status": "error", "error": f"선행 작업 병합 실패: {output[-2000:]}",
                              "workspace_id": branch.id, "workspace_path": branch.path}
                    task.update(status="error", error=result["error"])
                    await announce()
                    return result
        write_text(Path(branch.path) / ".ana" / "delegation-running.json", json.dumps({
            "origin": thread_id, "title": title,
            "prompt": mask_secrets(original_prompt, secrets or []), "verify": current_verifier(),
        }, ensure_ascii=False))
        timing = timeline_blocks.TurnTiming()
        task["started_at"] = timing.started_at
        if branch_send is not None:
            await branch_send(branch.id, {"type": "prompt", "text": mask_secrets(original_prompt, secrets or []),
                                          "agent": selected.agent, "started_at": timing.started_at})
        await announce()
        cancelled = False
        try:
            result = await run_checked(
                routes, task, prompt, branch.path,
                worker_factory=worker_factory, usage_tracker=usage_tracker,
                announce=announce, secrets=secrets, activity=activity,
                agent_id=agent_id, cooldowns=cooldowns,
            )
        except asyncio.CancelledError:
            cancelled = True
            task.update(status="error", error="작업이 취소되었습니다.")
            raise
        except Exception as exc:
            error = mask_secrets(str(exc), secrets or [])
            task.update(status="error", error=error)
            result = {"status": "error", "error": error, "output": _text_so_far(task)}
        finally:
            task["duration_ms"] = timing.finish()
            if save_branch_turn is not None:
                try:
                    await save_branch_turn(branch, original_prompt,
                                           task.get("output") or _text_so_far(task), task)
                except Exception as exc:
                    task["history_error"] = mask_secrets(str(exc), secrets or [])
            if cancelled:
                with contextlib.suppress(Exception):
                    await announce()
                    if branch_send is not None:
                        await branch_send(branch.id, {"type": "cancelled", "text": "", "is_error": False,
                                                      "duration_ms": task["duration_ms"]})
        prepared = {}
        if result["status"] == "done" and prepare_task_branch is not None:
            try:
                prepared = await prepare_task_branch(branch, title, task)
            except Exception as exc:
                prepared = {"status": "failed", "detail": mask_secrets(str(exc), secrets or [])}
            if prepared["status"] not in ("ready", "empty"):
                result["status"] = "error"
                result["error"] = f"작업 브랜치 준비 실패: {prepared.get('detail') or prepared['status']}"
                task.update(status="error", error=result["error"])
        result["commit"] = prepared.get("commit")
        notice = branches.task_branch_notice(branch.branch, branch.id, prepared)
        result["output"] = f"{result.get('output') or ''}\n\n{notice}".strip()
        if task.get("history_error"):
            result["output"] += f"\n브랜치 대화 기록 저장 실패: {task['history_error']}"
        task["output"] = result["output"]
        await announce()
        if branch_send is not None:
            await branch_send(branch.id, {"type": "result" if result["status"] == "done" else "error",
                                          "text": result["output"], "is_error": result["status"] != "done",
                                          "duration_ms": task["duration_ms"]})
        result["workspace_path"] = branch.path
        result["workspace_id"] = branch.id
        return result

    # Git callers without registered branches hand the lead a local worktree.
    tree = (
        await worktrees.create(workspace_dir, agent_id, thread_id=thread_id)
        if workspace_dir
        else None
    )
    cwd = tree.path if tree is not None else workspace_dir
    timing = timeline_blocks.TurnTiming()
    task["started_at"] = timing.started_at
    try:
        result = await run_checked(
            routes, task, prompt, cwd,
            worker_factory=worker_factory, usage_tracker=usage_tracker,
            announce=announce, secrets=secrets, activity=activity,
            agent_id=agent_id, cooldowns=cooldowns,
        )
    finally:
        task["duration_ms"] = timing.finish()
    if tree is not None:
        prepared = {}
        if result["status"] == "done":
            outcome = await branches.prepare_worktree(tree, f"ANA delegate: {title}")
            prepared = {"status": outcome.status, "commit": outcome.commit}
            if outcome.status not in ("ready", "empty"):
                result.update(status="error", error=outcome.detail)
                task.update(status="error", error=outcome.detail)
        notice = branches.task_branch_notice(tree.branch, "", prepared)
        result["output"] = f"{result.get('output') or ''}\n\n{notice}".strip()
        task["output"] = result["output"]
    await announce()
    return result


async def _run_ladder(
    routes, task: dict, prompt: str, cwd: str, *, worker_factory, usage_tracker,
    announce, secrets, activity, agent_id: str, cooldowns, resume=None,
) -> dict:
    """Runs one delegated task down the worker ladder, in `cwd`.

    Split out so the caller's `finally` can always merge and remove the
    worktree — the same shape `_work_the_task` has in the fan-out."""
    for index, route in enumerate(routes):
        task.update(agent=route.agent, model=route.model, tier=route.tier, status="running", output="",
                    blocks=[], session_id=None)
        await announce()
        idle_for = 0.0
        ran_for = 0.0
        idle_clean = False
        base_head = await _head(cwd)
        run = None
        try:
            for_task = getattr(worker_factory, "for_task", None)
            arguments = (route.agent, route.model, route.effort, Scope(), cwd)
            adapter = for_task(agent_id, *arguments) if for_task is not None else worker_factory(*arguments)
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
                    session_id=(resume[2] if resume and resume[:2] == (route.agent, route.model) else None),
                    on_session=lambda session_id: task.update(session_id=session_id),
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
            # A stalled worker that left no commit and no dirty files did no
            # work, so retrying the task on the next rung cannot duplicate it.
            # That is precisely when an idle timeout used to be terminal even
            # though the branch was still untouched.
            idle_clean = not await _has_work(cwd, base_head)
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
        can_fail_over = (
            idle_clean
            if idle_for
            else not ran_for
        )
        if index + 1 < len(routes) and can_fail_over:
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


async def _head(cwd: str) -> str:
    code, output = await worktrees.git("rev-parse", "HEAD", cwd=cwd)
    return output.strip() if code == 0 else ""


async def _has_work(cwd: str, base_head: str) -> bool:
    code, status = await worktrees.git("status", "--porcelain", cwd=cwd)
    if code != 0 or status.strip():
        return True
    return bool(base_head) and await _head(cwd) != base_head


def _text_so_far(task: dict) -> str:
    return "".join(
        block.get("text", "")
        for block in task.get("blocks") or []
        if block.get("kind") == "text"
    )
