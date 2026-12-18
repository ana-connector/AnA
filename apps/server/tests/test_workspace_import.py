"""Repository imports preserve branches, credentials and existing checkouts."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from apps.server.app import workspace_import as imports
from apps.server.app.workspace_git import git
from packages.orchestrator.workspaces import run_workspace_migrations


def request(pool=None):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=pool, secret_cipher=None)))


@pytest.mark.parametrize("url", ["https://github.com/org/.github.git", "git@github.com:org/project.git"])
def test_repository_normalization(url):
    assert imports.repository_name(url) in ("org/.github", "org/project")


@pytest.mark.parametrize("url", ["https://secret@github.com/org/repo", "https://example.com/org/repo", "https://github.com/org/..", "https://github.com/org/.git", "https://github.com/org/...git", "https://github.com/org/repo?token=secret"])
def test_invalid_repository_url(url):
    with pytest.raises(HTTPException):
        imports.repository_name(url)


@pytest.mark.asyncio
async def test_repository_list_needs_token_and_paginates(monkeypatch):
    monkeypatch.setattr(imports, "token_for", AsyncMock(return_value=""))
    api = AsyncMock()
    monkeypatch.setattr(imports, "github", api)
    assert (await imports.repositories(request(), page=1))["connected"] is False
    api.assert_not_awaited()
    monkeypatch.setattr(imports, "token_for", AsyncMock(return_value="fixture-token"))
    api.return_value = [dict(name="repo", full_name="org/repo", html_url="https://github.com/org/repo", clone_url="https://github.com/org/repo.git")] * 50
    result = await imports.repositories(request(), page=2)
    assert result["next_page"] == 3
    assert "fixture-token" not in str(result)
    assert api.call_args.kwargs["token"] == "fixture-token"


@pytest.mark.asyncio
async def test_zero_kilobyte_repo_can_have_branches(monkeypatch):
    monkeypatch.setattr(imports, "token_for", AsyncMock(return_value=""))
    monkeypatch.setattr(imports, "existing_workspaces", AsyncMock(return_value=[]))
    monkeypatch.setattr(imports, "github", AsyncMock(side_effect=[
        dict(name="repo", full_name="org/repo", html_url="url", clone_url="url", size=0),
        [{"name": "main"}],
    ]))
    result = await imports.describe_repository(request(), "https://github.com/org/repo", page=1)
    assert result["branches"] == ["main"] and not result["empty"]


@pytest.mark.asyncio
async def test_empty_repository_metadata(monkeypatch):
    monkeypatch.setattr(imports, "token_for", AsyncMock(return_value=""))
    monkeypatch.setattr(imports, "existing_workspaces", AsyncMock(return_value=[]))
    monkeypatch.setattr(imports, "github", AsyncMock(side_effect=[
        dict(name="repo", full_name="org/repo", html_url="url", clone_url="url"),
        HTTPException(409, "Git Repository is empty."),
    ]))
    assert (await imports.describe_repository(request(), "https://github.com/org/repo", page=1))["empty"]


@pytest.mark.asyncio
async def test_clone_branch_auto_name_and_reuse(db_pool, monkeypatch, tmp_path):
    await run_workspace_migrations(db_pool)
    source = tmp_path / "source"
    source.mkdir()
    await git(str(source), "init", "-b", "main")
    await git(str(source), "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "--allow-empty", "-m", "initial")
    await git(str(source), "branch", "feature")
    calls = []

    async def local_clone(path, *args, **kwargs):
        calls.append((args, kwargs))
        if "clone" in args:
            assert "fixture-secret" not in kwargs["env"].values()
            askpass = Path(kwargs["env"]["GIT_ASKPASS"])
            assert askpass.exists() and "fixture-secret" not in askpass.read_text()
            assert "fixture-secret" not in str(args)
            args = tuple(str(source) if value == "https://github.com/org/repo.git" else value for value in args)
            kwargs = {**kwargs, "env": {**kwargs["env"], "GIT_ALLOW_PROTOCOL": "file:https"}}
        return await git(path, *args, **kwargs)

    monkeypatch.setattr(imports, "git", local_clone)
    monkeypatch.setattr(imports, "token_for", AsyncMock(return_value="fixture-secret"))
    first = await imports.import_repository(request(db_pool), url="git@github.com:org/repo.git", name="", path=None, branch="feature", reuse_existing=True)
    assert first["name"] == "repo" and not first["reused"]
    assert (await git(first["path"], "branch", "--show-current")).strip() == "feature"
    # The mock transport changes the local origin; restore what real Git saves.
    await git(first["path"], "remote", "set-url", "origin", "https://github.com/org/repo.git")
    again = await imports.import_repository(request(db_pool), url="https://github.com/org/repo", name="Again", path=None, branch="feature", reuse_existing=True)
    assert again["id"] == first["id"] and again["reused"]
    assert sum("clone" in args for args, _ in calls) == 1
    assert not Path(next(kwargs["env"]["GIT_ASKPASS"] for args, kwargs in calls if "clone" in args)).exists()


@pytest.mark.asyncio
async def test_failed_clone_redacts_token_and_cleans_owned_folder(monkeypatch, tmp_path):
    destination = tmp_path / "failed"
    monkeypatch.setattr(imports, "token_for", AsyncMock(return_value="fixture-secret"))
    monkeypatch.setattr(imports, "git", AsyncMock(side_effect=HTTPException(409, "failed fixture-secret")))
    with pytest.raises(HTTPException) as failure:
        await imports.import_repository(request(), url="https://github.com/org/repo", name="repo", path=str(destination))
    assert "fixture-secret" not in str(failure.value.detail)
    assert not destination.exists()
    destination.mkdir()
    marker = destination / "keep.txt"
    marker.write_text("existing data")
    with pytest.raises(HTTPException) as conflict:
        await imports.import_repository(request(), url="https://github.com/org/repo", name="repo", path=str(destination))
    assert conflict.value.status_code == 409 and marker.read_text() == "existing data"


@pytest.mark.asyncio
async def test_saved_global_token_is_reused(monkeypatch):
    for name in imports.GITHUB_TOKEN_NAMES:
        monkeypatch.delenv(name, raising=False)
    loader = AsyncMock(return_value=[SimpleNamespace(scope="global", name="GITHUB_PERSONAL_ACCESS_TOKEN", value="saved-secret")])
    monkeypatch.setattr(imports, "load_secrets", loader)
    assert await imports.token_for(request()) == "saved-secret"
    assert loader.call_args.kwargs["scope"] == "global"


@pytest.mark.asyncio
async def test_cancelled_clone_removes_only_new_destination(monkeypatch, tmp_path):
    import asyncio
    destination = tmp_path / "cancelled"
    ready = asyncio.Event()

    async def wait_for_clone(*args, **kwargs):
        (destination / "partial").write_text("incomplete")
        ready.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(imports, "token_for", AsyncMock(return_value=""))
    monkeypatch.setattr(imports, "git", wait_for_clone)
    operation = asyncio.create_task(imports.import_repository(request(), url="https://github.com/org/repo", name="Repo", path=str(destination)))
    await ready.wait()
    operation.cancel()
    with pytest.raises(asyncio.CancelledError):
        await operation
    assert not destination.exists()


@pytest.mark.asyncio
async def test_invalid_branch_does_not_start_clone(monkeypatch, tmp_path):
    destination = tmp_path / "invalid-branch"
    monkeypatch.setattr(imports, "token_for", AsyncMock(return_value=""))
    clone = AsyncMock(wraps=git)
    monkeypatch.setattr(imports, "git", clone)
    with pytest.raises(HTTPException):
        await imports.import_repository(request(), url="https://github.com/org/repo", name="Repo", path=str(destination), branch="--upload-pack=other")
    assert clone.await_count == 1
    assert clone.call_args.args[1] == "check-ref-format"
    assert not destination.exists()
