"""The MCP registry: role scoping, placeholder substitution, and the reasons
a server is left out."""
import textwrap

import pytest

from packages.mcp.registry import Registry, load_registry
from packages.orchestrator.settings import LEAD_INSTRUCTIONS

SAMPLE = textwrap.dedent(
    """
    servers:
      - name: git
        description: local git
        command: /bin/sh
        args: ["-c", "mcp-server-git --repository {workspace}"]
        roles: [worker]
      - name: postgres
        command: /bin/sh
        env:
          DATABASE_URI: "{database_url}"
        roles: [worker]
      - name: github
        command: /bin/sh
        env:
          TOKEN: "{secret:GITHUB_PERSONAL_ACCESS_TOKEN}"
        requires_env: [GITHUB_PERSONAL_ACCESS_TOKEN]
        roles: [worker]
      - name: notes
        command: /bin/sh
        roles: [lead, worker]
        enabled: false
    """
)


@pytest.fixture
def registry(tmp_path):
    path = tmp_path / "mcp.yaml"
    path.write_text(SAMPLE, encoding="utf-8")
    return Registry.from_yaml(path)


def test_worker_gets_scoped_servers(registry):
    resolved, _ = registry.resolve(
        "worker", workspace_dir="/w", database_url="postgres://x", secrets={}
    )
    assert [server.name for server in resolved] == ["git", "postgres"]


def test_lead_gets_nothing_it_is_not_scoped_for(registry):
    resolved, skipped = registry.resolve("lead", secrets={})
    assert resolved == []
    reasons = {entry.name: entry.reason for entry in skipped}
    assert "lead 역할 범위 밖" in reasons["git"]


def test_placeholders_are_substituted(registry):
    resolved, _ = registry.resolve(
        "worker", workspace_dir="/home/hello/workspace", database_url="postgres://ana"
    )
    git = next(server for server in resolved if server.name == "git")
    postgres = next(server for server in resolved if server.name == "postgres")
    assert git.args[-1].endswith("--repository /home/hello/workspace")
    assert postgres.env["DATABASE_URI"] == "postgres://ana"


def test_server_needing_an_unregistered_secret_is_skipped(registry):
    _, skipped = registry.resolve("worker", secrets={})
    reasons = {entry.name: entry.reason for entry in skipped}
    assert "GITHUB_PERSONAL_ACCESS_TOKEN" in reasons["github"]


def test_registered_secret_enables_the_server_and_never_lands_in_argv(registry):
    resolved, _ = registry.resolve(
        "worker", secrets={"GITHUB_PERSONAL_ACCESS_TOKEN": "ghp_secret"}
    )
    github = next(server for server in resolved if server.name == "github")
    assert github.env["TOKEN"] == "ghp_secret"
    assert all("ghp_secret" not in arg for arg in github.args)


def test_disabled_server_is_skipped_with_that_reason(registry):
    _, skipped = registry.resolve("worker", secrets={})
    reasons = {entry.name: entry.reason for entry in skipped}
    assert "비활성화" in reasons["notes"]


def test_missing_executable_is_a_skip_not_a_failure(tmp_path):
    path = tmp_path / "mcp.yaml"
    path.write_text(
        "servers:\n  - name: ghost\n    command: definitely-not-installed\n", encoding="utf-8"
    )
    resolved, skipped = Registry.from_yaml(path).resolve("worker")
    assert resolved == []
    assert "실행 파일 없음" in skipped[0].reason


def test_secret_names_collects_every_reference(registry):
    assert registry.secret_names() == ("GITHUB_PERSONAL_ACCESS_TOKEN",)


def test_duplicate_names_are_rejected(tmp_path):
    path = tmp_path / "mcp.yaml"
    path.write_text(
        "servers:\n  - name: git\n    command: /bin/sh\n  - name: git\n    command: /bin/sh\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate"):
        Registry.from_yaml(path)


def test_broken_registry_file_yields_an_empty_registry_not_an_exception(tmp_path, monkeypatch):
    path = tmp_path / "mcp.yaml"
    path.write_text("servers:\n  - name: nameless\n", encoding="utf-8")  # no command
    monkeypatch.setenv("ANA_MCP_REGISTRY", str(path))
    assert load_registry().names() == ()


def test_shipped_registry_exposes_read_tools_to_lead():
    """The gate grants lead tool calls only while execute mode is active."""
    registry = load_registry()
    # `branch` is lead-only on purpose: a branch is a structural decision
    # about where work happens, and two workers of one fan-out creating them
    # is how a project grows checkouts nobody asked for.
    assert set(registry.names_for("lead")) == {
        "git", "postgres", "github", "ask", "schedule", "delegate", "branch", "figma", "playwright",
    }
    assert set(registry.names_for("worker")) == {
        "git", "postgres", "github", "ask", "figma", "playwright",
    }


def test_playwright_is_headless_and_uses_isolated_profiles():
    server = next(server for server in load_registry().servers if server.name == "playwright")
    assert server.enabled
    assert server.command == "npx"
    assert "--headless" in server.args
    assert "--isolated" in server.args
    assert "--no-sandbox" in server.args
    assert server.args[server.args.index("--executable-path") + 1] == "/usr/bin/chromium"


def test_lead_can_use_github_with_existing_credential_requirements():
    registry = load_registry()
    assert "github" in registry.names_for("lead")
    assert "github" in registry.names_for("worker")
    server = next(server for server in registry.servers if server.name == "github")
    assert server.requires_env == ("GITHUB_PERSONAL_ACCESS_TOKEN",)
    resolved, skipped = registry.resolve("lead", secrets={}, check_command=False)
    assert "github" not in {entry.name for entry in resolved}
    assert any(
        entry.name == "github" and "GITHUB_PERSONAL_ACCESS_TOKEN" in entry.reason
        for entry in skipped
    )
    resolved, _ = registry.resolve(
        "lead", secrets={"GITHUB_PERSONAL_ACCESS_TOKEN": "synthetic-token"},
        check_command=False,
    )
    github = next(entry for entry in resolved if entry.name == "github")
    assert github.env["GITHUB_PERSONAL_ACCESS_TOKEN"] == "synthetic-token"
    assert all("synthetic-token" not in arg for arg in github.args)


@pytest.mark.parametrize("agent", ["claude", "codex", "kimi", "cursor"])
def test_assembled_lead_prompt_keeps_routine_git_work_direct(agent, monkeypatch, tmp_path):
    from packages.orchestrator.settings import system_prompt_for
    from packages.orchestrator.planner import build_planning_prompt

    monkeypatch.setenv("ANA_STATE_DIR", str(tmp_path))
    prompt = system_prompt_for(agent, "lead")
    for requirement in (
        "Do not allocate a worker branch",
        "Continue delegating feature implementation and fixes",
        "remote fetch and push URLs",
        "refs/heads/main",
        "never force push",
        "clean worktree and --ff-only",
        "dirty/diverged",
        "authorized names and targets",
        "governance approvals",
        "independent remote read",
        "destructive history operations",
    ):
        assert requirement in prompt
    assert "worker-only tools belong to workers" not in prompt
    plan = build_planning_prompt("Push main and publish the requested release")
    assert "these directly without a worker branch" in plan
    assert "Delegate implementation and fixes" in plan
