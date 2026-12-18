"""GitHub credentials reach remote operations without entering URLs or logs."""
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from apps.server.app import workspace_git as git
from apps.server.app import workspace_development as development
from apps.server.app.github_credentials import GITHUB_CREDENTIAL_CONFIG, GITHUB_TOKEN_NAMES, github_credentials


def test_askpass_is_ephemeral_and_only_answers_for_the_expected_repository(tmp_path):
    target = "https://github.com/owner/repository.git"
    with github_credentials(target, "fixture-secret") as environment:
        script = Path(environment["GIT_ASKPASS"])
        assert script.stat().st_mode & 0o777 == 0o700
        assert script.with_name("password").stat().st_mode & 0o777 == 0o600
        assert "fixture-secret" not in script.read_text()
        assert "fixture-secret" not in environment.values()

        def fill(url):
            return subprocess.run(
                ["git", "-c", "credential.useHttpPath=true", *GITHUB_CREDENTIAL_CONFIG, "credential", "fill"],
                cwd=tmp_path, input=f"url={url}\n\n", capture_output=True, text=True,
                env={**os.environ, **environment, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1",
                     "GIT_CONFIG_GLOBAL": os.devnull},
            )

        for url in (target, target + "/"):
            result = fill(url)
            assert result.returncode == 0 and "password=fixture-secret\n" in result.stdout
        for url in ("https://example.com/owner/repository.git", "https://github.com.evil.example/owner/repository.git",
                    "https://github.com/owner/another.git", "https://github.com"):
            result = fill(url)
            assert result.returncode != 0 and "fixture-secret" not in result.stdout
    assert not script.parent.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["fetch", "pull", "push"])
async def test_git_actions_receive_token_without_url_changes(monkeypatch, action):
    calls = []

    async def execute(path, *args, **kwargs):
        calls.append((args, kwargs))
        if args[0] == "remote":
            return "https://github.com/owner/repository.git\n"
        if args[0] == "config":
            return "upstream\n"
        if args[0] == "symbolic-ref":
            return "feature\n"
        if args[0] == "rev-parse":
            return "fixture-sha\n"
        assert "fixture-secret" not in str(args)
        assert "credential.helper=" in args
        assert "fixture-secret" not in kwargs["env"].values()
        assert kwargs["env"]["ANA_GIT_REPOSITORY"] == "owner/repository.git"
        assert Path(kwargs["env"]["GIT_ASKPASS"]).exists()
        return ""

    monkeypatch.setattr(git, "git", execute)
    monkeypatch.setattr(git, "changes", AsyncMock(return_value={"files": []}))
    monkeypatch.setattr(git.worktrees, "current_branch", AsyncMock(return_value="feature"))
    await git.git_action(SimpleNamespace(path="/tmp/fixture"), action, "", "", token="fixture-secret")
    network = [(args, kwargs) for args, kwargs in calls if action in args]
    assert len(network) == 1
    assert not Path(network[0][1]["env"]["GIT_ASKPASS"]).exists()
    if action == "pull":
        assert any(args[-1] == "upstream" for args, _ in calls if args[0] == "remote")
        assert "--ff-only" in network[0][0]
        assert "--no-autostash" in network[0][0]
        assert network[0][1]["env"]["LC_ALL"] == "C"
        assert network[0][1]["env"]["LANGUAGE"] == ""


@pytest.mark.asyncio
async def test_git_failure_redacts_url_credentials_before_truncating(tmp_path):
    url = "https://user:" + "x" * 1250 + "@example.com"
    with pytest.raises(HTTPException) as failure:
        await git.git(str(tmp_path), "-c", f"alias.fail=!echo {url} >&2; exit 1", "fail")
    assert failure.value.detail == "https://[REDACTED]@example.com"


@pytest.mark.asyncio
async def test_other_hosts_never_receive_github_token(monkeypatch):
    execute = AsyncMock(side_effect=["https://example.com/owner/repo.git", "done"])
    monkeypatch.setattr(git, "git", execute)
    assert await git.authenticated_git("/tmp/fixture", "fetch", "origin", token="fixture-secret") == "done"
    assert "env" not in execute.call_args.kwargs


@pytest.mark.asyncio
async def test_push_to_multiple_destinations_stops_before_pushing(monkeypatch):
    execute = AsyncMock(return_value="https://github.com/owner/repo.git\nhttps://example.com/owner/repo.git\n")
    monkeypatch.setattr(git, "git", execute)
    with pytest.raises(HTTPException) as failure:
        await git.authenticated_git("/tmp/fixture", "push", "origin", token="fixture-secret")
    assert failure.value.status_code == 409
    execute.assert_awaited_once_with("/tmp/fixture", "remote", "get-url", "--push", "--all", "origin")


@pytest.mark.asyncio
async def test_github_fetch_url_does_not_authorize_a_different_push_host(tmp_path, monkeypatch):
    root = str(tmp_path)
    await git.git(root, "init", "-b", "main")
    await git.git(root, "remote", "add", "origin", "https://github.com/owner/repo.git")
    await git.git(root, "remote", "set-url", "--push", "origin", "https://example.com/owner/repo.git")
    real_git = git.git

    async def mock_transport(path, *args, **kwargs):
        if "push" in args:
            assert args == ("push", "origin")
            assert "env" not in kwargs
            return "done"
        return await real_git(path, *args, **kwargs)

    monkeypatch.setattr(git, "git", mock_transport)
    assert await git.authenticated_git(root, "push", "origin", token="fixture-secret") == "done"


@pytest.mark.asyncio
async def test_push_only_updates_the_current_branch_and_preserves_remote_on_rejection(tmp_path, monkeypatch):
    remote = tmp_path / "remote.git"
    checkout = tmp_path / "checkout"
    remote.mkdir()
    checkout.mkdir()
    await git.git(str(remote), "init", "--bare", "-b", "main")
    await git.git(str(checkout), "init", "-b", "main")
    workspace = SimpleNamespace(path=str(checkout))
    await git.git(str(checkout), *git.worktrees.IDENTITY, "commit", "--allow-empty", "-m", "first")
    first = (await git.git(str(checkout), "rev-parse", "HEAD")).strip()
    await git.git(str(checkout), "remote", "add", "origin", str(remote))
    await git.git(str(checkout), "config", "push.followTags", "true")
    await git.git(str(checkout), *git.worktrees.IDENTITY, "tag", "-a", "v1", "-m", "not part of branch push")
    for name in GITHUB_TOKEN_NAMES:
        monkeypatch.setenv(name, "fixture-secret")
    seen = tmp_path / "hook-ran"
    hook = checkout / ".git/hooks/pre-push"
    hook.write_text(f"""#!/bin/sh
if env | grep -Eq '^({'|'.join(GITHUB_TOKEN_NAMES)})='; then exit 1; fi
touch '{seen}'
""")
    hook.chmod(0o700)
    assert await git.git_action(workspace, "push", "", "", token="fixture-secret") == {"branch": "main", "commit": first}
    assert seen.exists()
    assert (await git.git(str(remote), "for-each-ref", "--format=%(refname)")).splitlines() == ["refs/heads/main"]

    await git.git(str(checkout), *git.worktrees.IDENTITY, "commit", "--allow-empty", "--amend", "-m", "diverged")
    with pytest.raises(HTTPException, match="rejected"):
        await git.git_action(workspace, "push", "", "", token="fixture-secret")
    assert (await git.git(str(remote), "rev-parse", "refs/heads/main")).strip() == first


@pytest.mark.asyncio
async def test_git_errors_redact_tokens(monkeypatch):
    execute = AsyncMock(side_effect=["https://github.com/owner/repo.git", HTTPException(409, "failed fixture-secret")])
    monkeypatch.setattr(git, "git", execute)
    with pytest.raises(HTTPException) as failure:
        await git.authenticated_git("/tmp/fixture", "fetch", "origin", token="fixture-secret")
    assert "fixture-secret" not in failure.value.detail


@pytest.mark.asyncio
async def test_github_push_permission_denial_is_not_retried(monkeypatch):
    execute = AsyncMock(side_effect=["https://github.com/owner/repo.git", HTTPException(
        409, "remote: Write access to repository not granted. The requested URL returned error: 403",
    )])
    monkeypatch.setattr(git, "git", execute)
    with pytest.raises(HTTPException, match="Write access to repository not granted"):
        await git.authenticated_git("/tmp/fixture", "push", "origin", token="fixture-secret")
    assert execute.await_count == 2


@pytest.mark.asyncio
async def test_missing_authentication_has_actionable_message(monkeypatch):
    execute = AsyncMock(side_effect=["https://github.com/owner/repo.git", HTTPException(409, "terminal prompts disabled")])
    monkeypatch.setattr(git, "git", execute)
    with pytest.raises(HTTPException) as failure:
        await git.authenticated_git("/tmp/fixture", "fetch", "origin")
    assert "토큰을 연결" in failure.value.detail


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["fetch", "pull", "push"])
async def test_development_route_supplies_saved_token(monkeypatch, action):
    workspace = SimpleNamespace(id="fixture", path="/tmp/fixture")
    monkeypatch.setattr(development, "find_workspace", AsyncMock(return_value=workspace))
    monkeypatch.setattr(development, "token_for", AsyncMock(return_value="fixture-secret"))
    operation = AsyncMock(return_value={"status": "done"})
    monkeypatch.setattr(development.git, "git_action", operation)
    monkeypatch.setattr(development, "record_activity", AsyncMock())
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=None)))
    await development.git_action(request, "fixture", development.GitAction(action=action))
    assert operation.call_args.kwargs["token"] == "fixture-secret"
