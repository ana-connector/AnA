"""Lead-triggered workers use shared routing, including provider failover."""
import asyncio
from pathlib import Path

from packages.adapters.base import AdapterEvent, AgentAdapter
from packages.governance.secrets import Secret
from packages.orchestrator.activity import ActivityTracker
from packages.orchestrator import context as shared_context
from packages.orchestrator.context import SharedContext
from apps.server.app.delegation import DelegationManager, run_routed_task
from apps.server.app.websocket import branch_turn_content


async def test_a_worker_that_finishes_is_answered_in_one_call():
    """The point of the long wait: no second tool call, no second worker."""
    active: set[asyncio.Task] = set()
    manager = DelegationManager(active, wait_seconds=5)
    starts = 0

    async def worker():
        nonlocal starts
        starts += 1
        await asyncio.sleep(0.05)
        return {"status": "done", "output": "completed"}

    result = await manager.request(1, "작업", "prompt", worker)
    assert result["status"] == "done"
    assert result["output"] == "completed"
    assert starts == 1


async def test_default_delegation_returns_immediately_and_reports_once():
    active = set()
    manager = DelegationManager(active)
    finished = asyncio.Event()
    reports = []

    async def worker():
        await finished.wait()
        return {"status": "done", "output": "completed"}

    async def report(task_id, result):
        reports.append((task_id, result))

    manager.on_complete = report
    first = await manager.request(1, "작업", "prompt", worker)
    assert first["status"] == "running"
    assert await manager.request(1, "작업", "prompt", worker) == first
    finished.set()
    await asyncio.gather(*list(active))
    assert reports == [(first["task_id"], {"status": "done", "output": "completed"})]


async def test_long_delegation_poll_and_retry_keep_one_worker():
    finished = asyncio.Event()
    active: set[asyncio.Task] = set()
    # Short on purpose: a worker outliving the wait is the case being tested.
    manager = DelegationManager(active, wait_seconds=0.01)
    starts = 0

    async def worker():
        nonlocal starts
        starts += 1
        await finished.wait()
        return {"status": "done", "output": "completed"}

    first = await manager.request(1, "작업", "same prompt", worker)
    retry = await manager.request(1, "작업", "same prompt", worker)
    assert first == retry
    assert first["status"] == "running"
    assert starts == 1

    finished.set()
    result = await manager.request(1, "", "", worker, first["task_id"])
    assert result == {"status": "done", "output": "completed", "task_id": first["task_id"]}
    assert (await manager.request(1, "작업", "same prompt", worker)) == result
    assert starts == 1


async def test_distinct_branch_names_do_not_share_a_worker():
    manager = DelegationManager(set(), wait_seconds=5)
    starts = 0

    async def worker():
        nonlocal starts
        starts += 1
        return {"status": "done", "output": "ok"}

    first = await manager.request(1, "작업", "same", worker, name="One", branch_name="feat/one")
    second = await manager.request(1, "작업", "same", worker, name="Two", branch_name="feat/two")
    assert first["task_id"] != second["task_id"]
    assert starts == 2

class FakeUsage:
    def __init__(self):
        self.recorded = []

    def snapshot(self):
        return {}

    def record_tokens(self, agent, tokens, usd=0.0):
        self.recorded.append((agent, tokens, usd))


class FakeWorker(AgentAdapter):
    def __init__(self, answer, *, failed=False):
        self.answer = answer
        self.failed = failed
        self.env = {}

    async def run_stream(self, prompt, session_id=None):
        yield AdapterEvent(type="result", text=self.answer, is_error=self.failed,
                           usage={"input_tokens": 2, "output_tokens": 3})

    async def terminate(self):
        return None


async def test_delegated_branch_keeps_the_workers_native_session(tmp_path, monkeypatch):
    from types import SimpleNamespace

    _routing(tmp_path, monkeypatch)
    checkout = tmp_path / "branch"
    checkout.mkdir()
    branch = SimpleNamespace(id="project--branch", branch="ana/branch/branch", path=str(checkout))
    saved = []

    class SessionWorker(FakeWorker):
        async def run_stream(self, prompt, session_id=None):
            yield AdapterEvent(type="result", text="done", session_id="worker-session")

    result = await run_routed_task(
        "task", "prompt", worker_factory=lambda *args: SessionWorker("done"),
        workspace_dir=str(tmp_path), usage_tracker=FakeUsage(), native_agents={},
        send=lambda frame: asyncio.sleep(0),
        create_task_branch=lambda title: asyncio.sleep(0, result=branch),
        save_branch_turn=lambda *args: asyncio.sleep(0, result=saved.append(args)),
    )

    assert result["status"] == "done"
    assert saved[0][3]["session_id"] == "worker-session"


async def test_persistent_branch_reports_success_and_preserves_files(tmp_path, monkeypatch):
    from types import SimpleNamespace

    _routing(tmp_path, monkeypatch)
    checkout = tmp_path / "branch"
    checkout.mkdir()
    branch = SimpleNamespace(id="project::worker", branch="ana/branch/worker", path=str(checkout))
    saved = []
    frames = []

    async def create(name):
        assert name == "기능 수정"
        return branch

    async def save(*args):
        saved.append(args)

    class Writer(FakeWorker):
        async def run_stream(self, prompt, session_id=None):
            (checkout / "change.txt").write_text("work")
            async for event in super().run_stream(prompt, session_id):
                yield event

    async def send(frame):
        frames.append(frame)

    result = await run_routed_task(
        "기능 수정", "implement", worker_factory=lambda *args: Writer("완료"),
        workspace_dir=str(tmp_path), usage_tracker=FakeUsage(), native_agents={}, send=send,
        create_task_branch=create, save_branch_turn=save,
    )
    assert result["status"] == "done"
    assert branch.branch in result["output"]
    assert (checkout / "change.txt").read_text() == "work"
    assert saved[0][0] == branch
    assert frames[-1]["task"]["workspace_id"] == branch.id


async def test_completed_worker_publishes_branch_progress_and_ready_commit(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from apps.server.app.websocket import branch_turn_content

    _routing(tmp_path, monkeypatch)
    checkout = tmp_path / "branch"
    checkout.mkdir()
    branch = SimpleNamespace(id="project--task", branch="ana/branch/task", path=str(checkout))
    branch_frames = []
    stored = []

    async def publish(branch_id, frame):
        branch_frames.append((branch_id, frame))

    async def prepare(*args):
        return {"status": "ready", "commit": "abc123"}

    async def save(_branch, instruction, output, task):
        stored.append(branch_turn_content(instruction, output, task, [])[2])

    result = await run_routed_task(
        "task", "prompt", worker_factory=lambda *args: FakeWorker("done"),
        workspace_dir=str(tmp_path), usage_tracker=FakeUsage(), native_agents={},
        send=lambda frame: asyncio.sleep(0),
        create_task_branch=lambda title: asyncio.sleep(0, result=branch),
        save_branch_turn=save,
        prepare_task_branch=prepare, branch_send=publish,
    )
    assert result["status"] == "done"
    assert "작업 커밋: abc123. 리드 검토 및 병합 대기." in result["output"]
    assert [frame["type"] for _, frame in branch_frames][0] == "prompt"
    assert [frame["type"] for _, frame in branch_frames][-1] == "result"
    assert all(branch_id == branch.id for branch_id, _ in branch_frames)
    assert branch_frames[0][1]["started_at"] > 0
    assert branch_frames[-1][1]["duration_ms"] == stored[0]["duration_ms"]


async def test_persistent_branch_uses_explicit_names_and_saves_original_request(tmp_path, monkeypatch):
    from types import SimpleNamespace

    _routing(tmp_path, monkeypatch)
    branch = SimpleNamespace(id="project--feature", branch="feat/feature", path=str(tmp_path))
    created = []
    saved = []

    async def create(name, branch_name):
        created.append((name, branch_name))
        return branch

    async def send(frame):
        pass

    result = await run_routed_task(
        "작업", "Original request", name="Feature name", branch_name="feat/feature",
        worker_factory=lambda *args: FakeWorker("Final response"),
        workspace_dir=str(tmp_path), usage_tracker=FakeUsage(), native_agents={},
        send=send, create_task_branch=create,
        save_branch_turn=lambda *args: _save(saved, *args),
    )
    assert result["status"] == "done"
    assert created == [("Feature name", "feat/feature")]
    assert saved[0][1] == "Original request"
    assert saved[0][2] == "Final response"


async def _save(saved, *args):
    saved.append(args)


def test_branch_history_preserves_final_result_after_streamed_conversation():
    secret = Secret(scope="global", name="TOKEN", value="secret-value")
    prompt, response, meta = branch_turn_content(
        "Use secret-value", "Final secret-value result",
        {"blocks": [{"kind": "text", "text": "Working"},
                    {"kind": "tool", "tool": {"input": "secret-value"}}]},
        [secret],
    )
    assert "secret-value" not in str((prompt, response, meta))
    assert prompt.startswith("Use ")
    assert meta["blocks"][0]["text"] == "Working"
    assert meta["blocks"][1]["kind"] == "tool"
    assert "Final " in meta["blocks"][2]["text"]


async def test_persistent_branch_reports_worker_failure(tmp_path, monkeypatch):
    from types import SimpleNamespace

    _routing(tmp_path, monkeypatch)
    branch = SimpleNamespace(id="project::worker", branch="ana/branch/worker", path=str(tmp_path))
    saved = []

    async def create(name):
        return branch

    async def save(*args):
        saved.append(args)

    async def send(frame):
        pass

    result = await run_routed_task(
        "작업", "implement", worker_factory=lambda *args: FakeWorker("실패", failed=True),
        workspace_dir=str(tmp_path), usage_tracker=FakeUsage(), native_agents={}, send=send,
        create_task_branch=create, save_branch_turn=save,
    )
    assert result["status"] == "error"
    assert branch.branch in result["output"]
    assert saved[0][3]["status"] == "error"


async def test_worker_failure_keeps_the_cli_error_before_an_empty_result(tmp_path, monkeypatch):
    _routing(tmp_path, monkeypatch)

    class ErrorThenResult(FakeWorker):
        async def run_stream(self, prompt, session_id=None):
            yield AdapterEvent(
                type="error",
                text="Variant unavailable for opencode/mimo-v2.6-flash-free: medium",
                is_error=True,
            )
            yield AdapterEvent(type="result", text="", is_error=True)

    async def send(frame):
        return None

    result = await run_routed_task(
        "작업", "do it", worker_factory=lambda *args: ErrorThenResult(""),
        workspace_dir=str(tmp_path), usage_tracker=FakeUsage(),
        native_agents={}, send=send,
    )

    assert result["status"] == "error"
    assert "Variant unavailable" in result["error"]


async def test_persistent_branch_keeps_history_on_cancellation(tmp_path, monkeypatch):
    from types import SimpleNamespace

    _routing(tmp_path, monkeypatch)
    branch = SimpleNamespace(id="project::worker", branch="ana/branch/worker", path=str(tmp_path))
    started = asyncio.Event()
    saved = []
    frames = []

    class Waiting(FakeWorker):
        async def run_stream(self, prompt, session_id=None):
            yield AdapterEvent(type="text", text="부분 작업")
            started.set()
            await asyncio.Event().wait()

    async def create(name):
        return branch

    async def save(*args):
        saved.append(args)

    async def send(frame):
        frames.append(frame)

    running = asyncio.create_task(run_routed_task(
        "작업", "implement", worker_factory=lambda *args: Waiting(""),
        workspace_dir=str(tmp_path), usage_tracker=FakeUsage(), native_agents={}, send=send,
        create_task_branch=create, save_branch_turn=save,
    ))
    await started.wait()
    running.cancel()
    import pytest
    with pytest.raises(asyncio.CancelledError):
        await running
    assert saved[0][2] == "부분 작업"
    assert frames[-1]["task"]["status"] == "error"


async def test_delegation_starts_at_lead_route_and_shows_korean_title(tmp_path, monkeypatch):
    rules = tmp_path / "routing.yaml"
    rules.write_text("lead:\n  - agent: claude\n    tier: High\n"
                     "  - agent: codex\n    model: gpt-6-sol\n    tier: Medium\n")
    monkeypatch.setenv("ANA_ROUTING_RULES", str(rules))
    seen = []
    built = []
    frames = []
    tasks = {}

    def factory(agent, model, effort, scope, cwd):
        seen.append((agent, model, cwd))
        worker = FakeWorker("목록을 확인했습니다.")
        worker.command_prefix = ["docker", "exec", "-i", "ana-ws"]
        built.append(worker)
        return worker

    async def send(frame):
        frames.append(frame)

    result = await run_routed_task(
        "저장소 조회", "List my repositories", worker_factory=factory,
        workspace_dir=str(tmp_path), usage_tracker=FakeUsage(),
        native_agents=tasks, send=send, parent_tier="High",
    )

    assert seen == [("claude", None, str(tmp_path))]
    assert result == {"status": "done", "output": "목록을 확인했습니다.", "agent": "claude"}
    assert [frame["task"]["status"] for frame in frames] == ["running", "running", "done"]
    assert frames[-1]["task"]["title"] == "저장소 조회"
    assert next(iter(tasks.values()))["model"] is None
    assert frames[-1]["task"]["tier"] == "High"
    override = await run_routed_task(
        "별도 단계 조회", "List repositories", worker_factory=factory,
        workspace_dir=str(tmp_path), usage_tracker=FakeUsage(),
        native_agents=tasks, send=send, parent_tier="High", tier="Medium",
    )
    assert override["agent"] == "codex"
    assert frames[-1]["task"]["tier"] == "Medium"
    assert any(part.startswith("ANA_GATE_AGENT_ID=routed:")
               for part in built[0].command_prefix)


async def test_delegated_worker_falls_back_after_auth_failure(tmp_path, monkeypatch):
    rules = tmp_path / "routing.yaml"
    rules.write_text("lead:\n"
                     "  - agent: codex\n    model: gpt-6-sol\n"
                     "  - agent: kimi\n    model: kimi-code/k3\n")
    monkeypatch.setenv("ANA_ROUTING_RULES", str(rules))
    seen = []
    frames = []

    def factory(agent, model, effort, scope, cwd):
        worker = FakeWorker(
            "API Error: 403 Failed to authenticate" if agent == "codex" else "성공",
            failed=agent == "codex",
        )
        seen.append((agent, worker))
        return worker

    async def send(frame):
        frames.append(frame)

    result = await run_routed_task(
        "작업", "do it", worker_factory=factory, workspace_dir=str(tmp_path),
        usage_tracker=FakeUsage(), native_agents={}, send=send,
    )

    assert [agent for agent, _ in seen] == ["codex", "kimi"]
    assert all(worker.env.get("ANA_GATE_AGENT_ID") for _, worker in seen)
    assert result["status"] == "done" and result["agent"] == "kimi"
    assert frames[-1]["task"]["model"] == "kimi-code/k3"


async def test_delegated_output_masks_registered_secrets(tmp_path, monkeypatch):
    rules = tmp_path / "routing.yaml"
    rules.write_text("lead:\n"
                     "  - agent: codex\n")
    monkeypatch.setenv("ANA_ROUTING_RULES", str(rules))
    frames = []

    async def send(frame):
        frames.append(frame)

    result = await run_routed_task(
        "조회", "read", worker_factory=lambda *args: FakeWorker("key=secret-value-123"),
        workspace_dir=str(tmp_path), usage_tracker=FakeUsage(),
        native_agents={}, send=send,
        secrets=[Secret(scope="global", name="TEST_KEY", value="secret-value-123")],
    )

    assert "secret-value-123" not in result["output"]
    assert "secret-value-123" not in frames[-1]["task"]["output"]


async def test_a_delegated_worker_that_goes_quiet_returns_what_it_did(tmp_path, monkeypatch):
    """The lead used to wait a fixed 30 minutes and then be told only
    "timeout" — so it redid the worker's work by hand, verification and all.
    Now the wait ends when the worker stops reporting, and what it said goes
    back with the reason it stopped."""
    rules = tmp_path / "routing.yaml"
    rules.write_text("lead:\n  - agent: codex\n")
    monkeypatch.setenv("ANA_ROUTING_RULES", str(rules))
    monkeypatch.setenv("ANA_SUBAGENT_IDLE_TIMEOUT_SECONDS", "0.3")
    frames = []
    terminated = []

    class Stalling(AgentAdapter):
        def __init__(self):
            self.env = {}

        async def run_stream(self, prompt, session_id=None):
            yield AdapterEvent(type="text", text="스캐폴딩을 시작합니다.")
            await asyncio.sleep(10)  # the CLI is alive and says nothing more
            yield AdapterEvent(type="result", text="never arrives")

        async def terminate(self):
            terminated.append(True)

    async def send(frame):
        frames.append(frame)

    activity = ActivityTracker()
    result = await run_routed_task(
        "기반 세팅", "scaffold it", worker_factory=lambda *args: Stalling(),
        workspace_dir=str(tmp_path), usage_tracker=FakeUsage(),
        native_agents={}, send=send, activity=activity,
    )

    assert result["status"] == "error"
    assert "활동이 없어" in result["error"]
    # What it managed to say, not nothing.
    assert result["output"] == "스캐폴딩을 시작합니다."
    assert any(
        frame["task"]["status"] == "running"
        and frame["task"]["blocks"] == [{"kind": "text", "text": "스캐폴딩을 시작합니다."}]
        for frame in frames
    ), "partial worker narration should reach the UI before the worker finishes"
    assert frames[-1]["task"]["status"] == "timeout"
    assert frames[-1]["task"]["blocks"] == [
        {"kind": "text", "text": "스캐폴딩을 시작합니다."}
    ]
    # And its CLI is gone: an abandoned worker keeps working, and billing.
    assert terminated == [True]


def _git(*args, cwd) -> str:
    import subprocess

    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _repo(path):
    """A workspace a worktree can actually branch from."""
    path.mkdir()
    _git("init", "-b", "main", cwd=path)
    _git("config", "user.email", "test@localhost", cwd=path)
    _git("config", "user.name", "test", cwd=path)
    (path / "a.txt").write_text("base\n", encoding="utf-8")
    _git("add", "-A", cwd=path)
    _git("commit", "-m", "base", cwd=path)
    return path


def _routing(tmp_path, monkeypatch):
    rules = tmp_path / "routing.yaml"
    rules.write_text("lead:\n"
                     "  - agent: codex\n    model: gpt-6-sol\n")
    monkeypatch.setenv("ANA_ROUTING_RULES", str(rules))


async def test_a_delegated_worker_prepares_its_worktree_for_the_lead(
    tmp_path, monkeypatch
):
    _routing(tmp_path, monkeypatch)
    repo = _repo(tmp_path / "workspace")
    seen = []

    def factory(agent, model, effort, scope, cwd):
        seen.append(cwd)

        class Writer(FakeWorker):
            async def run_stream(self, prompt, session_id=None):
                (Path(cwd) / "b.txt").write_text("worker wrote this\n", encoding="utf-8")
                async for event in super().run_stream(prompt, session_id):
                    yield event

        return Writer("작업했습니다.")

    async def send(frame):
        return None

    result = await run_routed_task(
        "파일 추가", "Add b.txt", worker_factory=factory, workspace_dir=str(repo),
        usage_tracker=FakeUsage(), native_agents={}, send=send, thread_id="th",
    )

    # Not the workspace itself: its own checkout under .ana/worktrees/.
    assert seen and seen[0] != str(repo)
    assert ".ana/worktrees/" in seen[0].replace("\\", "/")
    assert result["status"] == "done"
    assert not (repo / "b.txt").exists()
    assert (Path(seen[0]) / "b.txt").read_text(encoding="utf-8") == "worker wrote this\n"
    commit = _git("rev-parse", "HEAD", cwd=seen[0])
    assert commit in result["output"]
    assert "리드 검토 및 병합 대기" in result["output"]


async def test_a_delegation_leaves_potential_conflicts_for_the_lead(
    tmp_path, monkeypatch
):
    _routing(tmp_path, monkeypatch)
    repo = _repo(tmp_path / "workspace")

    def factory(agent, model, effort, scope, cwd):
        class Conflicting(FakeWorker):
            async def run_stream(self, prompt, session_id=None):
                (Path(cwd) / "a.txt").write_text("worker's version\n", encoding="utf-8")
                # Meanwhile the lead changed the same line in the workspace.
                (repo / "a.txt").write_text("lead's version\n", encoding="utf-8")
                _git("add", "-A", cwd=repo)
                _git("commit", "-m", "lead", cwd=repo)
                async for event in super().run_stream(prompt, session_id):
                    yield event

        return Conflicting("고쳤습니다.")

    async def send(frame):
        return None

    result = await run_routed_task(
        "같은 줄 수정", "Edit a.txt", worker_factory=factory, workspace_dir=str(repo),
        usage_tracker=FakeUsage(), native_agents={}, send=send, thread_id="th",
    )

    # The lead reads one string, so the branch has to be in it — otherwise it
    # answers the user as though the change had been applied.
    assert result["status"] == "done"
    assert "리드 검토 및 병합 대기" in result["output"]
    assert "ana/" in result["output"]
    # The workspace is untouched and the work survives on its branch.
    assert (repo / "a.txt").read_text(encoding="utf-8") == "lead's version\n"
    assert "ana/" in _git("branch", "--format=%(refname:short)", cwd=repo)


async def test_a_plain_directory_shares_the_workspace_as_before(tmp_path, monkeypatch):
    _routing(tmp_path, monkeypatch)
    workspace = tmp_path / "plain"
    workspace.mkdir()
    seen = []

    def factory(agent, model, effort, scope, cwd):
        seen.append(cwd)
        return FakeWorker("했습니다.")

    async def send(frame):
        return None

    result = await run_routed_task(
        "작업", "Do it", worker_factory=factory, workspace_dir=str(workspace),
        usage_tracker=FakeUsage(), native_agents={}, send=send, thread_id="th",
    )

    assert seen == [str(workspace)]  # nothing to branch from, so nothing pretends to
    assert result["status"] == "done"


async def test_a_delegated_worker_is_handed_what_the_workspace_remembers(
    tmp_path, monkeypatch
):
    _routing(tmp_path, monkeypatch)
    workspace = tmp_path / "plain"
    workspace.mkdir()
    shared_context.remember(
        str(workspace),
        SharedContext(notes="The gate owns path confinement.", remember=True),
        title="게이트",
    )
    prompts = []

    def factory(agent, model, effort, scope, cwd):
        class Reader(FakeWorker):
            async def run_stream(self, prompt, session_id=None):
                prompts.append(prompt)
                async for event in super().run_stream(prompt, session_id):
                    yield event

        return Reader("읽었습니다.")

    async def send(frame):
        return None

    await run_routed_task(
        "작업", "Do it", worker_factory=factory, workspace_dir=str(workspace),
        usage_tracker=FakeUsage(), native_agents={}, send=send, thread_id="th",
    )

    assert "The gate owns path confinement." in prompts[0]
    assert prompts[0].rstrip().endswith("Do it")


async def test_delegate_verification_retries_only_failed_work(tmp_path, monkeypatch):
    from packages.orchestrator.verification import VerificationResult
    from apps.server.app import delegation
    from unittest.mock import AsyncMock

    checks = AsyncMock(side_effect=[
        VerificationResult(True, False, command="pytest", output="assertion failed"),
        VerificationResult(True, True, command="pytest"),
    ])
    monkeypatch.setattr(delegation.verification, "verify", checks)
    prompts = []

    def factory(*args):
        worker = FakeWorker("fixed")
        original = worker.run_stream

        async def record(prompt, session_id=None):
            prompts.append(prompt)
            async for event in original(prompt, session_id):
                yield event
        worker.run_stream = record
        return worker

    result = await run_routed_task(
        "수정", "Fix failing test", worker_factory=factory,
        workspace_dir=str(tmp_path), usage_tracker=FakeUsage(), native_agents={},
        send=AsyncMock(), verify="pytest",
    )
    assert result["status"] == "done"
    assert result["verification"]["passed"]
    assert len(prompts) == 2
    assert "assertion failed" in prompts[1]


async def test_delegate_blocked_verifier_cannot_report_success(tmp_path, monkeypatch):
    from packages.orchestrator.verification import VerificationResult
    from apps.server.app import delegation
    from unittest.mock import AsyncMock

    monkeypatch.setattr(delegation.verification, "verify", AsyncMock(return_value=
        VerificationResult(False, False, command="bad", reason="blocked")))
    result = await run_routed_task(
        "수정", "Fix", worker_factory=lambda *args: FakeWorker("done"),
        workspace_dir=str(tmp_path), usage_tracker=FakeUsage(), native_agents={},
        send=AsyncMock(), verify="bad",
    )
    assert result["status"] == "error"
    assert result["error"] == "blocked"


async def test_delegate_limits_concurrent_detached_workers(monkeypatch):
    monkeypatch.setenv("ANA_MAX_SUBAGENTS", "2")
    manager = DelegationManager(set())
    release = asyncio.Event()
    running = 0
    peak = 0

    async def work():
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await release.wait()
        running -= 1
        return {"status": "done"}

    for index in range(5):
        await manager.request(1, str(index), "work", work)
    await asyncio.sleep(0)
    assert peak == 2
    release.set()
    await asyncio.gather(*manager.by_id.values())
