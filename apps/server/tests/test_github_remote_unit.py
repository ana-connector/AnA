"""Offline coverage of GitHub remote safety and fast-forward-only pulls."""
import subprocess
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from apps.server.app.workspace_git import git_action, github_url


def test_github_url_rejects_credentials_and_other_hosts():
    assert github_url("https://github.com/example/project.git") == "https://github.com/example/project.git"
    assert github_url("git@github.com:example/project.git") == "git@github.com:example/project.git"
    for url in ("https://token@github.com/example/project", "https://example.com/a/b", "file:///tmp/a", "--upload-pack=evil"):
        with pytest.raises(HTTPException):
            github_url(url)


@pytest.mark.asyncio
async def test_pull_rejects_uncommitted_files(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "untracked").write_text("keep")
    with pytest.raises(HTTPException) as exc:
        await git_action(SimpleNamespace(path=str(tmp_path)), "pull", "", "")
    assert exc.value.status_code == 409
    assert (tmp_path / "untracked").read_text() == "keep"
