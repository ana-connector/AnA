"""Project lead lifecycle, background workers and bidirectional questions."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from apps.server.app.delegation import DelegationManager, run_routed_task
from packages.orchestrator.project import ProjectCoordinator
from apps.server.tests.test_delegation import FakeUsage, FakeWorker


async def project():
    events = AsyncMock()
    coordinator = ProjectCoordinator("project", None, events)
    coordinator.manager = DelegationManager(set())
    await coordinator.prepare_turn("Build A", "goal-a", False)
    return coordinator, events


async def test_new_request_keeps_existing_goal_and_worker():
    coordinator, _ = await project()
    await coordinator.add_task("one", "A", "Implement A", "goal-a", [], 0)
    coordinator.state["tasks"]["one"]["status"] = "running"
    context = await coordinator.prepare_turn("Build B", "goal-b", False)
    assert coordinator.current_goal == "goal-b"
    assert coordinator.state["goals"]["goal-a"]["status"] == "active"
    assert coordinator.state["tasks"]["one"]["status"] == "running"
    assert "Implement A" in context and "Build B" in context


async def test_worker_question_wakes_lead_and_waits_for_its_answer():
    coordinator, events = await project()
    await coordinator.add_task("one", "A", "Implement A", "goal-a", [], 0)
    coordinator.state["tasks"]["one"]["status"] = "running"
    pending = asyncio.create_task(coordinator.ask("routed:one", [{"question": "Which API?"}]))
    await asyncio.sleep(0)
    assert not pending.done()
    goal_id, kind, question = events.call_args.args
    assert (goal_id, kind) == ("goal-a", "worker_question")
    await coordinator.action("answer", question_id=question["id"], answers=["Use the existing API"])
    assert (await pending)["answers"] == ["Use the existing API"]
    assert coordinator.state["tasks"]["one"]["status"] == "running"
    assert coordinator.state["decisions"][-1]["answers"] == ["Use the existing API"]


async def test_fast_worker_completion_is_reported_without_waiting_for_peer():
    coordinator, events = await project()
    await coordinator.add_task("slow", "Slow", "Slow work", "goal-a", [], 0)
    await coordinator.add_task("fast", "Fast", "Fast work", "goal-a", [], 0)
    coordinator.state["tasks"]["slow"]["status"] = "running"
    await coordinator.finish_task("fast", {"status": "done", "output": "ready", "revision": 1})
    assert events.call_count == 1
    assert events.call_args.args[2]["id"] == "fast"
    assert coordinator.state["tasks"]["slow"]["status"] == "running"


async def test_revision_update_rejects_old_result_and_cancels_old_question():
    coordinator, _ = await project()
    await coordinator.add_task("one", "A", "Original", "goal-a", [], 0)
    coordinator.state["tasks"]["one"]["status"] = "running"
    pending = asyncio.create_task(coordinator.ask("routed:one", [{"question": "Old question?"}]))
    await asyncio.sleep(0)
    await coordinator.action("control", task_id="one", operation="update", instruction="New requirements")
    with pytest.raises(asyncio.CancelledError):
        await pending
    await coordinator.finish_task("one", {"status": "done", "revision": 1})
    assert coordinator.state["tasks"]["one"]["status"] == "superseded"
    assert coordinator.controls["one"].revision == 2


async def test_goal_cannot_finish_before_integration():
    coordinator, _ = await project()
    await coordinator.add_task("one", "A", "Implement", "goal-a", [], 0)
    await coordinator.finish_task("one", {"status": "done"})
    with pytest.raises(ValueError, match="미통합"):
        await coordinator.action("goal", goal_id="goal-a", status="done")
    coordinator.state["tasks"]["one"]["status"] = "integrated"
    await coordinator.action("goal", goal_id="goal-a", status="done")
    assert coordinator.state["goals"]["goal-a"]["status"] == "done"


async def test_dependency_wait_does_not_consume_worker_slot(monkeypatch):
    monkeypatch.setenv("ANA_MAX_SUBAGENTS", "1")
    manager = DelegationManager(set())
    release = asyncio.Event()
    started = []

    async def first():
        started.append("first")
        await release.wait()
        return {"status": "done"}

    async def second():
        started.append("second")
        return {"status": "done"}

    await manager.request(1, "first", "first", first, new_task_id="first")
    await manager.request(1, "second", "second", second, new_task_id="second", needs=("first",), priority=-10)
    await asyncio.sleep(0)
    assert started == ["first"]
    release.set()
    await asyncio.wait_for(asyncio.gather(*manager.by_id.values()), 1)
    assert started == ["first", "second"]


async def test_priority_changes_queued_execution_order(monkeypatch):
    monkeypatch.setenv("ANA_MAX_SUBAGENTS", "1")
    manager = DelegationManager(set())
    release = asyncio.Event()
    started = []

    async def work(name):
        started.append(name)
        if name == "running":
            await release.wait()
        return {"status": "done"}

    for name in ("running", "normal", "urgent"):
        await manager.request(1, name, name, lambda name=name: work(name), new_task_id=name)
    await asyncio.sleep(0)
    await manager.prioritize("urgent", -1)
    release.set()
    await asyncio.gather(*manager.by_id.values())
    assert started == ["running", "urgent", "normal"]


async def test_update_restarts_worker_on_same_checkout(tmp_path):
    coordinator, _ = await project()
    await coordinator.add_task("one", "A", "Original", "goal-a", [], 0)
    first_started = asyncio.Event()
    terminated = asyncio.Event()
    seen = []
    resumed_sessions = []

    class Worker(FakeWorker):
        async def run_stream(self, prompt, session_id=None):
            from packages.adapters.base import AdapterEvent
            seen.append(prompt)
            resumed_sessions.append(session_id)
            if len(seen) == 1:
                (tmp_path / "partial.txt").write_text("preserved")
                yield AdapterEvent(type="text", text="working", session_id="worker-session")
                first_started.set()
                await asyncio.Event().wait()
            assert (tmp_path / "partial.txt").read_text() == "preserved"
            async for event in super().run_stream(prompt, session_id):
                yield event

        async def terminate(self):
            terminated.set()

    worker = asyncio.create_task(run_routed_task(
        "A", "Original", worker_factory=lambda *args: Worker("done"),
        workspace_dir=str(tmp_path), usage_tracker=FakeUsage(), native_agents={},
        send=AsyncMock(), control=coordinator.controls["one"], task_id="one",
    ))
    await first_started.wait()
    coordinator.state["tasks"]["one"]["status"] = "running"
    await coordinator.action("control", task_id="one", operation="update", instruction="Changed API")
    result = await asyncio.wait_for(worker, 2)
    assert terminated.is_set()
    assert result["status"] == "done" and result["revision"] == 2
    assert "Changed API" in seen[1]
    assert resumed_sessions == [None, "worker-session"]


async def test_goals_and_completion_events_survive_reload(db_pool, tmp_path):
    from packages.orchestrator.workspaces import run_workspace_migrations, create_workspace
    await run_workspace_migrations(db_pool)
    await create_workspace(db_pool, name="Durable", path=str(tmp_path), workspace_id="durable-project")
    events = AsyncMock()
    coordinator = ProjectCoordinator("durable-project", db_pool, events)
    await coordinator.prepare_turn("Build A", "durable-goal", False)
    await coordinator.add_task("one", "A", "Implement", "durable-goal", [], 0)
    await coordinator.finish_task("one", {"status": "done", "workspace_id": "branch", "commit": "abc"})
    recovered_events = AsyncMock()
    recovered = ProjectCoordinator("durable-project", db_pool, recovered_events)
    await recovered.load()
    assert recovered.state["tasks"]["one"]["commit"] == "abc"
    assert recovered_events.call_count == 1
    event = recovered_events.call_args.args[2]
    await recovered.prepare_turn(f"[ANA GOAL durable-goal] [EVENT {event['event_id']}]", "internal", True)
    await recovered.acknowledge()
    after = ProjectCoordinator("durable-project", db_pool, AsyncMock())
    await after.load()
    after.submit.assert_not_called()


async def test_worker_question_gate_routes_to_lead_without_user_card():
    from types import SimpleNamespace
    from apps.server.app.gate import AskRequest, ProjectAction, gate_ask, gate_project
    from packages.governance.session import GateRegistry

    coordinator, events = await project()
    await coordinator.add_task("one", "A", "Implement", "goal-a", [], 0)
    coordinator.state["tasks"]["one"]["status"] = "running"
    registry = GateRegistry()
    browser = AsyncMock()
    session = registry.register("project", browser)
    session.project = coordinator
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(gate_registry=registry)))
    body = AskRequest(role="worker", agent_id="routed:one", questions=[
        {"question": "API?", "options": ["existing", "new"]},
    ])
    waiting = asyncio.create_task(gate_ask(request, body, session.token))
    await asyncio.sleep(0)
    question = events.call_args.args[2]
    response = await gate_project(request, ProjectAction(
        action="answer", question_id=question["id"], answers=["existing"],
    ), session.token)
    assert response["status"] == "ok"
    assert (await waiting)["answers"] == ["existing"]
    browser.assert_not_called()


async def test_runner_accepts_new_goal_while_its_worker_is_running():
    from apps.server.tests.test_runners import FakeGraph, TEXT, RESULT, _runner
    coordinator, _ = await project()
    runner = _runner(FakeGraph([TEXT, RESULT]))
    runner.gate_session.project = coordinator
    runner.gate_session.native_agents["routed:one"] = {"id": "native:routed:one", "status": "running"}
    worker = asyncio.create_task(asyncio.Event().wait())
    runner.gate_session.active_delegations.add(worker)
    try:
        await runner.submit("Build independent B", "auto", False, client_id="goal-b")
        for _ in range(100):
            if runner.graph.calls and not runner.busy:
                break
            await asyncio.sleep(0)
        assert runner.graph.calls == ["Build independent B"]
        assert not worker.done()
        assert "goal-b" in coordinator.state["goals"]
        assert runner.gate_session.native_agents["routed:one"]["status"] == "running"
    finally:
        await runner.close()


async def test_amendment_joins_existing_goal_and_tracks_completion():
    coordinator, _ = await project()
    await coordinator.prepare_turn("Change A login", "amendment", False)
    await coordinator.action("goal", goal_id="goal-a", criteria="New login", amends_request=True)
    assert coordinator.current_goal == "goal-a"
    assert coordinator.state["goals"]["amendment"]["linked_to"] == "goal-a"
    await coordinator.action("goal", goal_id="goal-a", status="done")
    assert coordinator.state["goals"]["amendment"]["status"] == "done"


def test_parallel_workers_keep_distinct_mcp_question_identities(tmp_path):
    import json
    from pathlib import Path
    from packages.mcp.wiring import resolve_for_role
    from packages.mcp.config_writer import write_claude_mcp_config

    paths = []
    commands = []
    for worker_id in ("one", "two"):
        servers, _ = resolve_for_role("worker", check_command=False, env={
            "ANA_GATE_TOKEN": "test-token", "ANA_GATE_ROLE": "worker",
            "ANA_GATE_AGENT_ID": worker_id,
        })
        ask = next(server for server in servers if server.name == "ask")
        assert ask.env["ANA_GATE_AGENT_ID"] == worker_id
        assert ask.env["ANA_GATE_ROLE"] == "worker"
        path = write_claude_mcp_config(servers, tmp_path, "worker")
        command = json.loads(path.read_text())["mcpServers"]["ask"]["command"]
        paths.append(path)
        commands.append(command)
    assert paths[0] != paths[1]
    assert commands[0] != commands[1]
    assert "ANA_GATE_AGENT_ID=one" in Path(commands[0]).with_name("ask.env").read_text()
    assert "ANA_GATE_AGENT_ID=two" in Path(commands[1]).with_name("ask.env").read_text()


async def test_goal_events_support_non_uuid_client_identifiers():
    coordinator, _ = await project()
    await coordinator.prepare_turn("Build B", "remote:message/42", False)
    goal_id = coordinator.current_goal
    assert goal_id != "remote:message/42"
    await coordinator.prepare_turn("[ANA GOAL goal-a] result", "event", True)
    assert coordinator.current_goal == "goal-a"
    await coordinator.prepare_turn(f"[ANA GOAL {goal_id}] result", "event-2", True)
    assert coordinator.current_goal == goal_id


async def test_project_lead_uses_detached_workers_even_with_legacy_plan_flag():
    from apps.server.tests.test_runners import FakeGraph, TEXT, RESULT, _runner
    coordinator, _ = await project()

    class Graph(FakeGraph):
        async def astream(self, state, **kwargs):
            assert state["plan_mode"] is False
            async for event in super().astream(state, **kwargs):
                yield event

    runner = _runner(Graph([TEXT, RESULT]))
    runner.gate_session.project = coordinator
    try:
        await runner.submit("Build A", "auto", True, client_id="requested")
        for _ in range(100):
            if runner.graph.calls and not runner.busy:
                break
            await asyncio.sleep(0)
        assert runner.graph.calls == ["Build A"]
    finally:
        await runner.close()


async def test_project_runtime_keeps_serving_requests_during_branch_work(db_pool, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from apps.server.app import websocket
    from apps.server.app.runners import RunnerRegistry
    from apps.server.tests.test_runners import FakeGraph, TEXT, RESULT
    from packages.governance.session import GateRegistry
    from packages.orchestrator.routing import ModelLadder, Rung
    from packages.orchestrator.workspaces import create_workspace, run_workspace_migrations
    from packages.orchestrator.worktrees import git, IDENTITY
    from apps.server.app import delegation
    from pathlib import Path

    for args in (("init", "-b", "main"), (*IDENTITY, "commit", "--allow-empty", "-m", "base")):
        code, output = await git(*args, cwd=str(tmp_path))
        assert code == 0, output
    await run_workspace_migrations(db_pool)
    workspace = await create_workspace(db_pool, name="Project", path=str(tmp_path))
    started = asyncio.Event()
    release = asyncio.Event()

    class Worker(FakeWorker):
        async def run_stream(self, prompt, session_id=None):
            started.set()
            await release.wait()
            (Path(self.cwd) / "feature.txt").write_text("feature")
            async for event in super().run_stream(prompt, session_id):
                yield event

    def adapter(token, **kwargs):
        worker = Worker("implemented")
        worker.cwd = kwargs["workspace_dir"]
        worker.env.update(kwargs.get("extra_env") or {})
        return worker

    monkeypatch.setattr(websocket, "enabled_agents", lambda: ["claude"])
    monkeypatch.setattr(websocket, "build_adapter", adapter)
    monkeypatch.setattr(websocket, "build_transcript", lambda: None)
    monkeypatch.setattr(websocket, "load_secrets", AsyncMock(return_value=[]))
    monkeypatch.setattr(delegation, "load_routing_table", lambda: ModelLadder([Rung(agent="claude")], {}))
    graph = FakeGraph([TEXT, RESULT])
    app = SimpleNamespace(state=SimpleNamespace(
        pool=db_pool, gate_registry=GateRegistry(), runners=RunnerRegistry(),
        graph=graph, secret_cipher=None, tracer=None, usage_tracker=FakeUsage(),
        embedding_model=Mock(embed_one=Mock(return_value=[0.1] * 384)),
    ))
    runner = await websocket._build_runner(
        app, thread_id=workspace.id, workspace_dir=workspace.path, workspace_name="Project",
        secret_env={}, registered_secrets=[], container_prefix=None, container_spec=None, container_error="",
    )
    app.state.runners.put(runner)
    try:
        await runner.submit("Build A", "claude", False, client_id="goal-a")
        for _ in range(100):
            if graph.calls and not runner.busy:
                break
            await asyncio.sleep(0.01)
        assigned = await runner.gate_session.delegate_worker("기능 A", "Implement feature A", branch_name="feat/feature-a")
        task_id = assigned["task_id"]
        task = runner.gate_session.project.state["tasks"][task_id]
        for _ in range(300):
            if started.is_set() or task["status"] in ("error", "cancelled"):
                break
            await asyncio.sleep(0.01)
        assert started.is_set(), task

        assert task["workspace_id"]
        assert not (tmp_path / "feature.txt").exists()
        await runner.submit("Build independent B", "claude", False, client_id="goal-b")
        for _ in range(100):
            if len(graph.calls) >= 2 and not runner.busy:
                break
            await asyncio.sleep(0.01)
        assert graph.calls[1] == "Build independent B"
        assert task["status"] == "running"
        release.set()
        for _ in range(200):
            if task["status"] == "done" and any("worker_result" in prompt for prompt in graph.calls):
                break
            await asyncio.sleep(0.01)
        assert task["status"] == "done"
        assert task["commit"]
        assert any("[ANA GOAL goal-a]" in prompt for prompt in graph.calls[2:])
        assert not (tmp_path / "feature.txt").exists()
    finally:
        await runner.close()


async def test_legacy_worker_recovery_can_delegate_without_a_prior_goal():
    coordinator = ProjectCoordinator("legacy", None, AsyncMock())
    await coordinator.prepare_turn("[ANA] Resume the preserved feature branch", "recovery-report", True)
    goal_id = coordinator.current_goal
    assert coordinator.state["goals"][goal_id]["recovered"] is True
    await coordinator.add_task("resumed", "Resume", "Finish preserved work", goal_id, [], 0)
    assert coordinator.state["tasks"]["resumed"]["goal_id"] == goal_id
