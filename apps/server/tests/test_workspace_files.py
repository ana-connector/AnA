"""File browsing stays inside a branch checkout and saves against a revision."""

import hashlib
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from apps.server.app import workspace_files


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "note.md").write_text("note\n", encoding="utf-8")

    async def get_workspace(_pool, _id):
        return SimpleNamespace(path=str(root))

    monkeypatch.setattr(workspace_files, "get_workspace", get_workspace)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=None)))
    return root, request


@pytest.mark.asyncio
async def test_tree_read_save_and_conflict(checkout):
    root, request = checkout
    tree = await workspace_files.list_files(request, "branch")
    assert [entry["name"] for entry in tree["entries"]] == ["docs", "README.md"]
    assert tree["git"] is True
    assert tree["entries"][1]["git_status"] == "??"

    opened = await workspace_files.read_file(request, "branch", "README.md")
    assert opened["content"] == "hello\n"
    saved = await workspace_files.write_file(
        request, "branch", "README.md",
        workspace_files.FileUpdate(content="edited\n", revision=opened["revision"]),
    )
    assert saved["revision"] == hashlib.sha256(b"edited\n").hexdigest()
    assert (root / "README.md").read_text() == "edited\n"
    with pytest.raises(HTTPException) as error:
        await workspace_files.write_file(
            request, "branch", "README.md",
            workspace_files.FileUpdate(content="stale", revision=opened["revision"]),
        )
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_parent_git_and_symlink_paths_are_rejected(checkout, tmp_path):
    root, request = checkout
    secret = tmp_path / "secret.txt"
    secret.write_text("private")
    (root / "link.txt").symlink_to(secret)
    for path in ("../secret.txt", ".git/config", "link.txt", "/etc/passwd"):
        with pytest.raises(HTTPException) as error:
            await workspace_files.read_file(request, "branch", path)
        assert error.value.status_code == 400
    assert "link.txt" not in [item["name"] for item in (await workspace_files.list_files(request, "branch"))["entries"]]


@pytest.mark.asyncio
async def test_image_preview_only_serves_supported_files(checkout):
    root, request = checkout
    (root / "icon.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    response = await workspace_files.preview_file(request, "branch", "icon.png")
    assert response.media_type == "image/png"
    assert response.headers["content-security-policy"] == "sandbox"
    with pytest.raises(HTTPException) as error:
        await workspace_files.preview_file(request, "branch", "README.md")
    assert error.value.status_code == 415


def test_pdf_preview_is_inline_and_rejects_non_pdf_content(checkout):
    root, _ = checkout
    pdf = b"%PDF-1.7\n%%EOF\n"
    (root / "My File.PDF").write_bytes(pdf)
    (root / "fake.pdf").write_text("<script>document.body.textContent = 'HTML'</script>")
    (root / "active.html").write_text("<h1>HTML</h1>")
    app = FastAPI()
    app.state.pool = None
    app.include_router(workspace_files.router)
    with TestClient(app) as client:
        path = "/workspaces/branch/files/preview"
        response = client.get(path, params={"path": "My File.PDF"})
        assert response.status_code == 200
        assert response.content == pdf
        assert response.headers["content-type"] == "application/pdf"
        assert response.headers["content-disposition"].startswith("inline;")
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "no-store"
        ranged = client.get(path, params={"path": "My File.PDF"}, headers={"Range": "bytes=0-7"})
        assert ranged.status_code == 206 and ranged.content == b"%PDF-1.7"
        for filename in ("fake.pdf", "active.html"):
            assert client.get(path, params={"path": filename}).status_code == 415
        content = "/workspaces/branch/files/content"
        assert client.get(content, params={"path": "My File.PDF"}).status_code == 415
        assert client.put(content, params={"path": "My File.PDF"}, json={
            "content": "overwrite", "revision": hashlib.sha256(pdf).hexdigest(),
        }).status_code == 415


@pytest.mark.asyncio
async def test_save_keeps_external_write_during_staging(checkout, monkeypatch):
    root, request = checkout
    target = root / "README.md"
    original = await workspace_files.read_file(request, "branch", target.name)
    real_fsync = workspace_files.os.fsync

    def external_save(fd):
        real_fsync(fd)
        target.write_text("saved elsewhere")

    monkeypatch.setattr(workspace_files.os, "fsync", external_save)
    with pytest.raises(HTTPException) as error:
        await workspace_files.write_file(request, "branch", target.name,
            workspace_files.FileUpdate(content="my draft", revision=original["revision"]))
    assert error.value.status_code == 409
    assert target.read_text() == "saved elsewhere"
    assert not list(root.glob(".ana-edit-*"))


@pytest.mark.asyncio
async def test_save_preserves_mode_and_guards_binary_content(checkout):
    root, request = checkout
    target = root / "README.md"
    target.chmod(0o751)
    original = await workspace_files.read_file(request, "branch", target.name)
    with pytest.raises(HTTPException) as error:
        await workspace_files.write_file(request, "branch", target.name,
            workspace_files.FileUpdate(content="a\x00b", revision=original["revision"]))
    assert error.value.status_code == 415
    assert target.read_bytes() == b"hello\n"
    await workspace_files.write_file(request, "branch", target.name,
        workspace_files.FileUpdate(content="a\r\nb\n", revision=original["revision"]))
    assert target.stat().st_mode & 0o777 == 0o751
    assert target.read_bytes() == b"a\r\nb\n"


@pytest.mark.asyncio
async def test_gitignore_marks_ignored_files_and_nested_entries(checkout):
    root, request = checkout
    (root / ".gitignore").write_text("secret.txt\ncache/\n", encoding="utf-8")
    (root / "secret.txt").write_text("hidden", encoding="utf-8")
    (root / "cache").mkdir()
    (root / "cache" / "inside.txt").write_text("hidden", encoding="utf-8")
    tree = await workspace_files.list_files(request, "branch")
    entries = {entry["name"]: entry for entry in tree["entries"]}
    assert entries["secret.txt"]["git_status"] == "!!"
    assert entries["secret.txt"]["git_ignore_rule"] == "secret.txt"
    assert entries["cache"]["git_status"] == "!!"
    nested = await workspace_files.list_files(request, "branch", "cache")
    assert nested["entries"][0]["git_status"] == "!!"
    assert tree["summary"]["untracked"] >= 1


@pytest.mark.asyncio
async def test_git_summary_distinguishes_staged_and_worktree_changes(checkout):
    root, request = checkout
    subprocess.run(["git", "add", "README.md"], cwd=root, check=True)
    (root / "README.md").write_text("changed after staging\n", encoding="utf-8")
    tree = await workspace_files.list_files(request, "branch")
    readme = next(entry for entry in tree["entries"] if entry["name"] == "README.md")
    assert readme["git_status"] == "AM"
    assert tree["summary"]["staged"] == 1
    assert tree["summary"]["modified"] == 1


@pytest.mark.asyncio
async def test_git_history_includes_remote_tracking_and_detached_head(checkout):
    root, request = checkout
    def git(*args):
        return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()

    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.com")
    git("add", "README.md")
    git("commit", "-m", "base")
    base = git("rev-parse", "HEAD")
    (root / "README.md").write_text("remote commit\n")
    git("commit", "-am", "remote ahead")
    git("update-ref", "refs/remotes/origin/main", git("rev-parse", "HEAD"))
    git("checkout", "--detach", base)
    history = await workspace_files.git_history(request, "branch")
    graph = history["commits"]
    assert any("origin/main" in commit["refs"] for commit in graph)
    assert any(commit["subject"] == "remote ahead" for commit in graph)
    assert any("HEAD" in commit["refs"] for commit in graph)
    assert all(len(commit["id"]) == 40 for commit in graph)
    assert git("rev-parse", "HEAD") == base


@pytest.mark.asyncio
async def test_git_history_empty_repository(checkout):
    _, request = checkout
    assert (await workspace_files.git_history(request, "branch"))["empty"]


@pytest.mark.asyncio
async def test_git_history_preserves_octopus_merge_parents_and_subject(checkout):
    root, request = checkout

    def git(*args):
        return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()

    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.com")
    git("add", "README.md")
    git("commit", "-m", "base")
    base = git("rev-parse", "HEAD")
    for name in ("one", "two", "three"):
        git("checkout", "-b", name, base)
        (root / f"{name}.txt").write_text(name)
        git("add", f"{name}.txt")
        git("commit", "-m", name)
    git("checkout", "master")
    git("merge", "--no-ff", "-m", "merge | * / \\ refs", "one", "two", "three")
    commits = (await workspace_files.git_history(request, "branch"))["commits"]
    merge = next(commit for commit in commits if commit["subject"].startswith("merge |"))
    assert len(merge["parents"]) == 4
    assert all(parent in {commit["id"] for commit in commits} for parent in merge["parents"])
    assert merge["subject"] == "merge | * / \\ refs"
