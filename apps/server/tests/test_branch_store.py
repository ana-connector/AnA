"""A branch as a registered workspace: created, merged, deleted."""
import subprocess
from pathlib import Path

import pytest
import pytest_asyncio
from packages.memory.db import EMBEDDING_DIMENSIONS

from packages.orchestrator.branches import BranchError
from packages.orchestrator.branch_store import (
    create_branch,
    delete_branch,
    delete_project_branches,
    merge_branch,
    finish_delegated_branch,
    prepare_delegated_branch,
)
from packages.orchestrator.workspaces import (
    create_workspace,
    get_workspace,
    list_branches,
    run_workspace_migrations,
    set_container_settings,
    set_workspace_system_prompt,
)


def _git(*args, cwd) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest_asyncio.fixture
async def workspace_pool(db_pool):
    await run_workspace_migrations(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM workspaces")
    return db_pool


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "workspace"
    path.mkdir()
    _git("init", "-b", "main", cwd=path)
    _git("config", "user.email", "test@localhost", cwd=path)
    _git("config", "user.name", "test", cwd=path)
    (path / "a.txt").write_text("base\n", encoding="utf-8")
    _git("add", "-A", cwd=path)
    _git("commit", "-m", "base", cwd=path)
    return path


async def test_create_branch_registers_a_child_workspace(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))

    branch = await create_branch(workspace_pool, project_id=project.id, name="인증")

    assert branch.parent_id == project.id
    assert branch.branch == "feat/auth"
    assert branch.base_branch == "main"
    assert Path(branch.path).is_dir()
    assert Path(branch.path).is_relative_to(repo / ".ana" / "branches")
    assert [w.id for w in await list_branches(workspace_pool, project.id)] == [branch.id]


async def test_branch_inherits_the_prompt_but_not_the_container(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))
    await set_workspace_system_prompt(workspace_pool, project.id, "한국어로 답해라")
    await set_container_settings(
        workspace_pool, project.id, enabled=True, image="python:3.13",
        ports=[{"host": 8080, "container": 80}],
    )

    branch = await create_branch(workspace_pool, project_id=project.id, name="auth")

    assert branch.system_prompt == "한국어로 답해라"
    # A branch checkout's .git points outside a per-workspace container's one
    # mount, and copied ports would collide with the project's own container.
    assert branch.container_enabled is False
    assert branch.container_ports == ()


async def test_a_branch_cannot_have_branches(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))
    branch = await create_branch(workspace_pool, project_id=project.id, name="auth")

    with pytest.raises(BranchError):
        await create_branch(workspace_pool, project_id=branch.id, name="deeper")


async def test_missing_workspace_error_identifies_the_requested_workspace(workspace_pool):
    with pytest.raises(BranchError, match="missing-project"):
        await create_branch(workspace_pool, project_id="missing-project", name="worker")


async def test_delegated_branch_starts_from_calling_branch_and_merges_back(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))
    parent = await create_branch(workspace_pool, project_id=project.id, name="parent")
    parent_path = Path(parent.path)
    (parent_path / "parent.txt").write_text("parent", encoding="utf-8")
    _git("add", "parent.txt", cwd=parent_path)
    _git("commit", "-m", "parent work", cwd=parent_path)

    child = await create_branch(workspace_pool, project_id=parent.id, name="worker", allow_nested=True)
    assert child.parent_id == parent.id
    assert child.base_branch == parent.branch
    assert (Path(child.path) / "parent.txt").read_text() == "parent"
    (Path(child.path) / "worker.txt").write_text("worker", encoding="utf-8")

    assert (await merge_branch(workspace_pool, child.id)).status == "merged"
    assert (parent_path / "worker.txt").read_text() == "worker"
    assert not (repo / "worker.txt").exists()


async def test_completed_delegation_commits_merges_and_preserves_turn_history(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))
    branch = await create_branch(workspace_pool, project_id=project.id, name="worker")
    path = Path(branch.path)
    (path / "worker.txt").write_text("done", encoding="utf-8")
    async with workspace_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO turns (thread_id, prompt, response, agent, embedding) VALUES (%s, %s, %s, %s, %s)",
            (branch.id, "do it", "done", "codex", str([0.0] * EMBEDDING_DIMENSIONS)),
        )

    prepared = await prepare_delegated_branch(workspace_pool, branch.id, "worker")
    assert prepared.status == "ready"
    assert prepared.commit == _git("rev-parse", "HEAD", cwd=path)
    assert not (repo / "worker.txt").exists()
    assert await get_workspace(workspace_pool, branch.id) is not None

    outcome = await finish_delegated_branch(workspace_pool, branch.id, "worker")
    assert outcome.status == "merged"
    assert outcome.retired is True
    assert outcome.commit == prepared.commit
    assert (repo / "worker.txt").read_text() == "done"
    assert not path.exists()
    assert await get_workspace(workspace_pool, branch.id) is None
    async with workspace_pool.connection() as conn:
        row = await (await conn.execute(
            "SELECT response, meta->>'delegated_branch' FROM turns WHERE thread_id = %s",
            (project.id,),
        )).fetchone()
    assert row == ("done", branch.id)


async def test_dirty_origin_is_committed_into_the_worker_branch(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))
    before = _git("rev-parse", "HEAD", cwd=repo)
    (repo / "user.txt").write_text("uncommitted", encoding="utf-8")

    branch = await create_branch(workspace_pool, project_id=project.id, name="worker")

    branch_path = Path(branch.path)
    assert branch_path.is_relative_to(repo / ".ana" / "branches")
    assert (branch_path / "user.txt").read_text() == "uncommitted"
    assert _git("status", "--porcelain", cwd=repo) == ""
    assert _git("log", "-1", "--format=%s", cwd=repo).startswith("ANA:")
    head = _git("rev-parse", "HEAD", cwd=repo)
    assert head != before
    assert head == _git("rev-parse", "HEAD", cwd=branch_path)


async def test_explicit_start_ref_does_not_commit_project_changes(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))
    start = _git("rev-parse", "HEAD", cwd=repo)
    (repo / "user.txt").write_text("draft", encoding="utf-8")

    branch = await create_branch(
        workspace_pool, project_id=project.id, name="worker", start_ref=start
    )

    assert (repo / "user.txt").read_text() == "draft"
    assert _git("rev-parse", "HEAD", cwd=repo) == start
    assert not (Path(branch.path) / "user.txt").exists()


async def test_dirty_origin_after_branching_keeps_completed_worker_branch_and_user_files(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))
    branch = await create_branch(workspace_pool, project_id=project.id, name="worker")
    (Path(branch.path) / "worker.txt").write_text("done", encoding="utf-8")
    assert (await prepare_delegated_branch(workspace_pool, branch.id, "worker")).status == "ready"
    (repo / "user.txt").write_text("uncommitted", encoding="utf-8")

    outcome = await finish_delegated_branch(workspace_pool, branch.id, "worker")
    assert outcome.status == "dirty"
    assert (repo / "user.txt").read_text() == "uncommitted"
    assert not (repo / "worker.txt").exists()
    assert Path(branch.path).exists()
    assert await get_workspace(workspace_pool, branch.id) is not None
    assert _git("log", "-1", "--format=%s", cwd=Path(branch.path)) == "ANA delegate: worker"


@pytest.mark.parametrize("unsafe", ["dirty", "ignored", "active"])
async def test_unsafe_worker_worktree_is_retained(workspace_pool, repo, unsafe):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))
    branch = await create_branch(workspace_pool, project_id=project.id, name="worker")
    path = Path(branch.path)
    before = _git("rev-parse", "HEAD", cwd=path)
    if unsafe == "dirty":
        (path / "notes.txt").write_text("unfinished", encoding="utf-8")
    elif unsafe == "ignored":
        (path / ".ana").mkdir()
        (path / ".ana" / "notes.txt").write_text("local data", encoding="utf-8")

    active_checks = iter([False, unsafe == "active"])
    outcome = await finish_delegated_branch(workspace_pool, branch.id, "worker", is_active=lambda: next(active_checks))

    assert not outcome.retired
    assert outcome.detail or outcome.retirement_error
    assert await get_workspace(workspace_pool, branch.id) is not None
    assert _git("rev-parse", "HEAD", cwd=path) == before
    if unsafe != "active":
        assert next(path.rglob("notes.txt")).is_file()


async def test_worker_commit_on_another_branch_is_preserved_and_reported(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))
    branch = await create_branch(workspace_pool, project_id=project.id, name="worker")
    path = Path(branch.path)
    _git("switch", "-c", "worker-other", cwd=path)
    (path / "worker.txt").write_text("done", encoding="utf-8")
    _git("add", "worker.txt", cwd=path)
    _git("commit", "-m", "worker changes", cwd=path)
    commit = _git("rev-parse", "HEAD", cwd=path)

    outcome = await finish_delegated_branch(workspace_pool, branch.id, "worker")

    assert outcome.status == "moved"
    assert "worker-other" in outcome.detail
    assert await get_workspace(workspace_pool, branch.id) is not None
    assert _git("rev-parse", "HEAD", cwd=path) == commit
    assert not (repo / "worker.txt").exists()


async def test_delegated_merge_conflict_keeps_worker_checkout(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))
    branch = await create_branch(workspace_pool, project_id=project.id, name="worker")
    path = Path(branch.path)
    (path / "a.txt").write_text("worker\n", encoding="utf-8")
    assert (await prepare_delegated_branch(workspace_pool, branch.id, "worker")).status == "ready"
    (repo / "a.txt").write_text("lead\n", encoding="utf-8")
    _git("commit", "-am", "lead change", cwd=repo)

    outcome = await finish_delegated_branch(workspace_pool, branch.id, "worker")

    assert outcome.status == "conflict" and outcome.paths == ("a.txt",)
    assert not outcome.retired
    assert (repo / "a.txt").read_text() == "lead\n"
    assert "<<<<<<<" in (path / "a.txt").read_text()
    assert await get_workspace(workspace_pool, branch.id) is not None


async def test_merge_branch_moves_the_work_into_the_project(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))
    branch = await create_branch(workspace_pool, project_id=project.id, name="auth")
    (Path(branch.path) / "b.txt").write_text("new\n", encoding="utf-8")

    outcome = await merge_branch(workspace_pool, branch.id)

    assert outcome.status == "merged"
    assert (repo / "b.txt").read_text(encoding="utf-8") == "new\n"
    # Merging is not deleting: the branch and its conversation stay.
    assert await get_workspace(workspace_pool, branch.id) is not None


async def test_delete_branch_removes_the_row_and_the_checkout(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))
    branch = await create_branch(workspace_pool, project_id=project.id, name="auth")
    path = Path(branch.path)

    await delete_branch(workspace_pool, branch.id)

    assert await get_workspace(workspace_pool, branch.id) is None
    assert not path.exists()


async def test_deleting_a_project_removes_its_branches(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))
    branch = await create_branch(workspace_pool, project_id=project.id, name="auth")
    # Unmerged work does not hold up the delete: the user is removing the
    # whole project, and the branch is part of what they are removing.
    (Path(branch.path) / "b.txt").write_text("new\n", encoding="utf-8")
    _git("add", "-A", cwd=Path(branch.path))
    _git("commit", "-m", "work", cwd=Path(branch.path))
    path = Path(branch.path)

    await delete_project_branches(workspace_pool, project.id)

    assert await get_workspace(workspace_pool, branch.id) is None
    assert not path.exists()


async def test_two_projects_can_each_have_a_branch_of_the_same_name(
    workspace_pool, tmp_path
):
    """Branch ids are scoped to their project; "auth" under two projects is
    two rows, not a collision that silently renames one of them."""
    ids = []
    for name in ("one", "two"):
        path = tmp_path / name
        path.mkdir()
        _git("init", "-b", "main", cwd=path)
        _git("config", "user.email", "test@localhost", cwd=path)
        _git("config", "user.name", "test", cwd=path)
        (path / "a.txt").write_text("base\n", encoding="utf-8")
        _git("add", "-A", cwd=path)
        _git("commit", "-m", "base", cwd=path)
        project = await create_workspace(workspace_pool, name=name, path=str(path))
        branch = await create_branch(workspace_pool, project_id=project.id, name="auth")
        ids.append(branch.id)

    assert ids == ["one--auth", "two--auth"]


async def test_a_branch_carries_a_label_and_a_git_name_separately(workspace_pool, repo):
    """"add some Feature" is for people; "feat/abc" is for git. Deriving the
    second from the first gave Korean names a digest nobody can read."""
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))

    branch = await create_branch(
        workspace_pool, project_id=project.id, name="add some Feature", branch="feat/abc"
    )

    assert branch.name == "add some Feature"
    assert branch.branch == "feat/abc"
    assert Path(branch.path).is_dir()


async def test_an_omitted_git_name_is_still_derived(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))

    branch = await create_branch(workspace_pool, project_id=project.id, name="auth")

    assert branch.branch == "feat/auth"


async def test_korean_titles_get_conventional_english_names(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))

    created = [
        await create_branch(workspace_pool, project_id=project.id, name=title)
        for title in ("로그인 화면 개선", "문서 오류 수정")
    ]

    assert [b.branch for b in created] == ["feat/login-screen-improve", "fix/docs-error"]


async def test_a_derived_name_that_is_taken_gets_a_short_number(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))

    first = await create_branch(workspace_pool, project_id=project.id, name="로그인 개선")
    second = await create_branch(workspace_pool, project_id=project.id, name="로그인 개선")
    third = await create_branch(workspace_pool, project_id=project.id, name="로그인 개선")

    assert [first.branch, second.branch, third.branch] == [
        "feat/login-improve", "feat/login-improve-2", "feat/login-improve-3",
    ]


async def test_an_unrenderable_label_is_refused_instead_of_named_feat_work(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))

    for label in ("가나다", "쿼카 도입", "!!!"):
        with pytest.raises(BranchError, match="브랜치 이름을 직접 지정"):
            await create_branch(workspace_pool, project_id=project.id, name=label)

    assert await list_branches(workspace_pool, project.id) == []
    assert not (Path(project.path) / ".ana" / "branches").exists()


async def test_an_explicit_name_that_is_taken_is_refused_not_numbered(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))
    await create_branch(workspace_pool, project_id=project.id, name="a", branch="feat/taken-name")

    with pytest.raises(BranchError, match="이미 있다"):
        await create_branch(workspace_pool, project_id=project.id, name="b", branch="feat/taken-name")


async def test_the_hint_names_a_branch_whose_title_has_no_readable_words(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))

    branch = await create_branch(
        workspace_pool, project_id=project.id, name="가나다", hint="Fix docs bugs in README"
    )

    assert branch.branch == "fix/docs-bugs-readme"


async def test_a_legacy_ana_branch_name_still_works_when_explicit(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))

    branch = await create_branch(
        workspace_pool, project_id=project.id, name="old", branch="ana/branch/old"
    )
    await delete_branch(workspace_pool, branch.id)

    assert branch.branch == "ana/branch/old"


async def test_a_git_name_git_refuses_is_reported_in_korean(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))

    with pytest.raises(BranchError) as refused:
        await create_branch(
            workspace_pool, project_id=project.id, name="bad", branch="feat/a..b"
        )

    assert "feat/a..b" in str(refused.value)
    assert not (repo / ".ana" / "branches").exists()


async def test_a_git_name_already_in_the_repo_is_refused(workspace_pool, repo):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))
    await create_branch(
        workspace_pool, project_id=project.id, name="first", branch="feat/abc"
    )

    with pytest.raises(BranchError):
        await create_branch(
            workspace_pool, project_id=project.id, name="second", branch="feat/abc"
        )


async def test_korean_named_branches_do_not_collide(workspace_pool, repo):
    """slugify keeps nothing from Hangul, so every Korean name used to slug to
    the same fallback — one branch per project, in a Korean UI."""
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))

    first = await create_branch(workspace_pool, project_id=project.id, name="인증")
    second = await create_branch(
        workspace_pool, project_id=project.id, name="결제 연동", branch="feat/payment-integration"
    )
    assert (first.branch, second.branch) == ("feat/auth", "feat/payment-integration")

    assert first.branch != second.branch
    assert first.path != second.path
    assert {w.name for w in await list_branches(workspace_pool, project.id)} == {
        "인증", "결제 연동",
    }


async def test_two_branches_with_the_same_name_get_distinct_checkouts(
    workspace_pool, repo
):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))

    first = await create_branch(workspace_pool, project_id=project.id, name="auth")
    second = await create_branch(workspace_pool, project_id=project.id, name="auth")

    assert first.branch != second.branch
    assert Path(first.path).is_dir() and Path(second.path).is_dir()


async def test_a_failed_registration_leaves_no_orphan_checkout(
    workspace_pool, repo, monkeypatch
):
    project = await create_workspace(workspace_pool, name="proj", path=str(repo))

    async def explode(*args, **kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr("packages.orchestrator.branch_store.create_workspace", explode)

    with pytest.raises(RuntimeError):
        await create_branch(workspace_pool, project_id=project.id, name="auth")

    assert not (repo / ".ana" / "branches" / "auth").exists()
