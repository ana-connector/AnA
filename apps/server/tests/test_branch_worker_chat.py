"""A branch chat continues the delegated worker's conversation."""
from types import SimpleNamespace

import pytest

from apps.server.app.runners import TurnRunner
from apps.server.app.graph import CLI_INSTRUCTIONS_VERSION
from apps.server.app import websocket
from packages.governance.session import GateRegistry


class Graph:
    def __init__(self, values=None):
        self.values = values or {}
        self.received = []

    async def aget_state(self, config):
        return SimpleNamespace(values=self.values)

    async def astream(self, state, *, config, stream_mode):
        self.received.append(state)
        yield {"type": "result", "text": "done"}


@pytest.mark.asyncio
async def test_first_branch_chat_resumes_its_worker_session():
    graph = Graph()
    gate = SimpleNamespace(turn_generation=0, native_agents={}, pending_native_titles=set(),
                           timeline=None)
    emitted = []

    async def emit(frame):
        emitted.append(frame)

    runner = SimpleNamespace(
        before_turn=None, graph=graph, gate_session=gate, emit=emit,
        config={"configurable": {"worker_branch": True,
                                 "initial_worker": {"agent": "codex", "session_id": "worker-123"}}},
    )
    await TurnRunner._run_turn(runner, "continue", "auto", True)

    state = graph.received[0]
    assert state["agent"] == "codex"
    assert state["session_id"] == "worker-123"
    assert state["session_ids"] == {"codex": "worker-123"}
    assert state["last_agent"] == "codex"
    assert state["instruction_version"] == CLI_INSTRUCTIONS_VERSION
    assert state["plan_mode"] is False


@pytest.mark.asyncio
async def test_existing_branch_checkpoint_wins_over_initial_worker():
    graph = Graph({"session_id": "new-456", "session_ids": {"codex": "new-456"},
                   "last_agent": "codex", "instruction_version": CLI_INSTRUCTIONS_VERSION})
    gate = SimpleNamespace(turn_generation=0, native_agents={}, pending_native_titles=set(),
                           timeline=None)

    async def emit(frame):
        pass

    runner = SimpleNamespace(
        before_turn=None, graph=graph, gate_session=gate, emit=emit,
        config={"configurable": {"worker_branch": True,
                                 "initial_worker": {"agent": "codex", "session_id": "old-123"}}},
    )
    await TurnRunner._run_turn(runner, "continue again", "auto", False)

    assert graph.received[0]["session_id"] == "new-456"


@pytest.mark.asyncio
async def test_branch_runner_builds_worker_adapters_and_reads_its_own_session(monkeypatch):
    roles = []

    class Adapter:
        def __init__(self, role):
            self.role = role
            self.command_prefix = None
            self.model = None
            self.effort = None
            self._process = None

        async def terminate(self):
            pass

    class Connection:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def execute(self, query, args):
            assert args == ("project--branch",)
            return self

        async def fetchone(self):
            return ("codex", "native-session")

    class Pool:
        def connection(self):
            return Connection()

    def build(_token, **kwargs):
        roles.append(kwargs["role"])
        return Adapter(kwargs["role"])

    monkeypatch.setattr(websocket, "enabled_agents", lambda: ["codex"])
    monkeypatch.setattr(websocket, "build_codex_adapter", build)
    monkeypatch.setattr(websocket, "build_transcript", lambda: None)
    state = SimpleNamespace(pool=Pool(), gate_registry=GateRegistry(), graph=Graph(),
                            tracer=None, usage_tracker=None, embedding_model=None)
    runner = await websocket._build_runner(
        SimpleNamespace(state=state), thread_id="project--branch", workspace_dir="/tmp/branch",
        workspace_name="branch", secret_env={}, registered_secrets=[],
        container_prefix=None, container_spec=None, container_error="", worker_branch=True,
    )
    try:
        assert roles == ["worker"]
        assert runner.gate_session.role == "worker"
        assert runner.config["configurable"]["initial_worker"] == {
            "agent": "codex", "session_id": "native-session"
        }
        assert runner.config["configurable"]["worker_branch"] is True
    finally:
        await runner.close()


@pytest.mark.asyncio
async def test_restart_reports_interrupted_task_branch_once(tmp_path, monkeypatch):
    interrupted = []
    markers = []
    for name in ("task", "other"):
        branch = tmp_path / name
        marker = branch / ".ana" / "delegation-running.json"
        marker.parent.mkdir(parents=True)
        marker.write_text("{}", encoding="utf-8")
        markers.append(marker)
        interrupted.append(SimpleNamespace(name=name, branch=f"ana/branch/{name}", path=str(branch)))
    submitted = []

    class Runner:
        async def submit(self, prompt, agent, plan_mode, *, internal=False):
            submitted.append((prompt, agent, plan_mode, internal))
            return True

    from packages.orchestrator import workspaces
    async def branches(pool, thread_id):
        assert thread_id == "project"
        return interrupted

    monkeypatch.setattr(workspaces, "list_branches", branches)
    await websocket.recover_interrupted_delegations(None, Runner(), "project")
    await websocket.recover_interrupted_delegations(None, Runner(), "project")
    assert len(submitted) == 1
    assert "ana/branch/task" in submitted[0][0]
    assert "ana/branch/other" in submitted[0][0]
    assert submitted[0][1:] == ("auto", False, True)
    assert all(not marker.exists() for marker in markers)


async def test_restart_skips_completion_already_recorded_in_history(tmp_path, monkeypatch):
    import json
    from unittest.mock import AsyncMock, MagicMock
    from packages.orchestrator import workspaces

    marker = tmp_path / ".ana" / "delegation-running.json"
    marker.parent.mkdir()
    marker.write_text(json.dumps({"result": {"status": "done"}, "report_id": "reported"}))
    branch = SimpleNamespace(id="project--task", name="task", branch="task", path=str(tmp_path))
    monkeypatch.setattr(workspaces, "list_branches", AsyncMock(return_value=[branch]))
    connection = AsyncMock()
    cursor = AsyncMock()
    cursor.fetchone.return_value = (1,)
    connection.execute.return_value = cursor
    pool = MagicMock()
    pool.connection.return_value.__aenter__ = AsyncMock(return_value=connection)
    pool.connection.return_value.__aexit__ = AsyncMock(return_value=False)
    runner = SimpleNamespace(submit=AsyncMock())
    await websocket.recover_interrupted_delegations(pool, runner, "project")
    runner.submit.assert_not_called()
    assert not marker.exists()
    assert connection.execute.call_args.args[1] == ("project", "reported")
