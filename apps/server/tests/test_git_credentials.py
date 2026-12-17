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
from apps.server.app.github_credentials import github_credentials


def test_askpass_is_ephemeral_and_only_answers_github():
    with github_credentials("fixture-secret") as environment:
        script = Path(environment["GIT_ASKPASS"])
        assert script.stat().st_mode & 0o777 == 0o700
        assert "fixture-secret" not in script.read_text()
        for prompt, expected in [("Username for 'https://github.com': ", "x-access-token"),
                                 ("Password for 'https://x-access-token@github.com': ", "fixture-secret")]:
            result = subprocess.run([str(script), prompt], env={**os.environ, **environment}, capture_output=True, text=True)
            assert result.returncode == 0 and result.stdout.strip() == expected
        for host in ("example.com", "github.com.evil.example"):
            result = subprocess.run([str(script), f"Password for 'https://x-access-token@{host}': "],
                                    env={**os.environ, **environment}, capture_output=True, text=True)
            assert result.returncode != 0 and "fixture-secret" not in result.stdout
    assert not script.exists()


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
        if args[0] == "rev-parse":
            return "fixture-sha\n"
        assert "fixture-secret" not in str(args)
        assert "credential.helper=" in args
        assert kwargs["env"]["ANA_GIT_PASSWORD"] == "fixture-secret"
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


@pytest.mark.asyncio
async def test_other_hosts_never_receive_github_token(monkeypatch):
    execute = AsyncMock(side_effect=["https://example.com/owner/repo.git", "done"])
    monkeypatch.setattr(git, "git", execute)
    assert await git.authenticated_git("/tmp/fixture", "fetch", "origin", token="fixture-secret") == "done"
    assert "env" not in execute.call_args.kwargs


@pytest.mark.asyncio
async def test_git_errors_redact_tokens(monkeypatch):
    execute = AsyncMock(side_effect=["https://github.com/owner/repo.git", HTTPException(409, "failed fixture-secret")])
    monkeypatch.setattr(git, "git", execute)
    with pytest.raises(HTTPException) as failure:
        await git.authenticated_git("/tmp/fixture", "fetch", "origin", token="fixture-secret")
    assert "fixture-secret" not in failure.value.detail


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
