"""Offline coverage of GitHub remote safety and fast-forward-only pulls."""
import subprocess
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from apps.server.app.workspace_git import git_action, github_url


def git(path, *args):
    return subprocess.check_output(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", *args], cwd=path,
    ).decode().strip()


def commit(path, content):
    (path / "file").write_text(content)
    git(path, "add", "file")
    git(path, "commit", "-qm", content)
    return git(path, "rev-parse", "HEAD")


@pytest.fixture
def checkouts(tmp_path):
    upstream = tmp_path / "upstream"
    checkout = tmp_path / "checkout"
    git(tmp_path, "init", "-qb", "main", str(upstream))
    commit(upstream, "base")
    git(tmp_path, "clone", "-q", "-o", "upstream", str(upstream), str(checkout))
    return upstream, checkout


async def pull(checkout):
    return await git_action(SimpleNamespace(path=str(checkout)), "pull", "", "")


def test_github_url_rejects_credentials_and_other_hosts():
    assert github_url("https://github.com/example/project.git") == "https://github.com/example/project.git"
    assert github_url("git@github.com:example/project.git") == "git@github.com:example/project.git"
    for url in ("https://token@github.com/example/project", "https://example.com/a/b", "file:///tmp/a", "--upload-pack=evil"):
        with pytest.raises(HTTPException):
            github_url(url)


@pytest.mark.asyncio
async def test_pull_fast_forwards_then_is_current(checkouts):
    upstream, checkout = checkouts
    expected = commit(upstream, "new")
    for _ in range(2):
        assert (await pull(checkout))["commit"] == expected
        assert (checkout / "file").read_text() == "new"


@pytest.mark.asyncio
async def test_pull_keeps_local_ahead_commits(checkouts):
    _, checkout = checkouts
    head = commit(checkout, "local only")
    assert (await pull(checkout))["commit"] == head
    assert (checkout / "file").read_text() == "local only"


@pytest.mark.asyncio
@pytest.mark.parametrize("local_remote", [False, True])
async def test_pull_divergence_preserves_head_index_and_worktree(checkouts, local_remote):
    upstream, checkout = checkouts
    if local_remote:
        git(checkout, "branch", "upstream-local")
        git(checkout, "branch", "--set-upstream-to=upstream-local")
        expected = commit(upstream, "remote change")
        git(checkout, "fetch", "--quiet", "upstream", "main:upstream-local")
    else:
        expected = commit(upstream, "remote change")
        # Before Pull, the tracking ref is stale and HEAD only looks ahead.
        assert git(checkout, "rev-parse", "@{upstream}") == git(checkout, "rev-parse", "HEAD")
    head = commit(checkout, "local change")
    git(checkout, "config", "pull.rebase", "true")
    git(checkout, "config", "rebase.autoStash", "true")
    index = (checkout / ".git/index").read_bytes()
    with pytest.raises(HTTPException) as exc:
        await pull(checkout)
    assert exc.value.status_code == 409
    assert "서로 다른 커밋" in exc.value.detail
    assert "HEAD...FETCH_HEAD" in exc.value.detail
    assert git(checkout, "rev-parse", "HEAD") == head
    assert git(checkout, "rev-parse", "FETCH_HEAD") == expected
    assert (checkout / ".git/index").read_bytes() == index
    assert (checkout / "file").read_text() == "local change"
    assert git(checkout, "status", "--porcelain") == ""


@pytest.mark.asyncio
async def test_pull_rejects_uncommitted_files(checkouts):
    upstream, checkout = checkouts
    commit(upstream, "remote change")
    (checkout / "file").write_text("keep tracked")
    git(checkout, "add", "file")
    (checkout / "file").write_text("keep unstaged")
    (checkout / "untracked").write_text("keep untracked")
    head = git(checkout, "rev-parse", "HEAD")
    index = (checkout / ".git/index").read_bytes()
    with pytest.raises(HTTPException) as exc:
        await pull(checkout)
    assert exc.value.status_code == 409
    assert "깨끗한 작업 트리" in exc.value.detail
    assert git(checkout, "rev-parse", "HEAD") == head
    assert git(checkout, "rev-parse", "@{upstream}") == head
    assert (checkout / ".git/index").read_bytes() == index
    assert (checkout / "file").read_text() == "keep unstaged"
    assert (checkout / "untracked").read_text() == "keep untracked"


@pytest.mark.asyncio
@pytest.mark.parametrize(("setup", "message"), [
    (("checkout", "--detach", "HEAD"), "현재 브랜치에 연결되어 있지 않습니다"),
    (("config", "--unset", "branch.main.merge"), "추적 브랜치가 없습니다"),
    (("config", "branch.main.merge", "refs/heads/missing"), "설정된 추적 브랜치를 가져오지 못했습니다"),
])
async def test_pull_distinguishes_unavailable_upstream(checkouts, setup, message):
    _, checkout = checkouts
    git(checkout, *setup)
    with pytest.raises(HTTPException) as exc:
        await pull(checkout)
    assert exc.value.status_code == 409
    assert message in exc.value.detail


@pytest.mark.asyncio
async def test_pull_does_not_call_failed_fetch_divergence(checkouts):
    upstream, checkout = checkouts
    commit(checkout, "local change")
    commit(upstream, "remote change")
    with pytest.raises(HTTPException, match="서로 다른 커밋"):
        await pull(checkout)
    # A stale FETCH_HEAD and a diverged tracking ref survive this failed fetch.
    git(checkout, "remote", "set-url", "upstream", str(upstream / "missing"))
    with pytest.raises(HTTPException) as exc:
        await pull(checkout)
    assert exc.value.status_code == 409
    assert "does not appear to be a git repository" in exc.value.detail
    assert "서로 다른 커밋" not in exc.value.detail
