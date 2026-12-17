"""Where a branch's git checkout and its workspace row meet.

`branches.py` runs git and knows nothing about the database; `workspaces.py`
runs SQL and knows nothing about git. This module is the only place that holds
both, so "create a branch" means one checkout and one row, and a half-done
create leaves neither.
"""
import contextlib
from dataclasses import replace
from typing import Optional

from psycopg_pool import AsyncConnectionPool

from packages.orchestrator import branches, worktrees
from packages.orchestrator.branch_names import suggest_branch_name
from packages.orchestrator.branches import NAME_REQUIRED, BranchCheckout, BranchError, MergeOutcome
from packages.orchestrator.workspaces import (
    BRANCH_ID_SEPARATOR,
    Workspace,
    create_workspace,
    forget_workspace,
    get_workspace,
    list_branches,
    set_workspace_icon,
    set_workspace_system_prompt,
)


class NoSuchBranch(BranchError):
    """The id names nothing at all — a 404 rather than something to fix."""


def checkout_for(project: Workspace, branch_row: Workspace) -> BranchCheckout:
    return BranchCheckout(
        path=branch_row.path,
        branch=branch_row.branch,
        base_branch=branch_row.base_branch,
        project=project.path,
    )


async def create_branch(
    pool: AsyncConnectionPool,
    *,
    project_id: str,
    name: str,
    branch: Optional[str] = None,
    icon: str = "",
    allow_nested: bool = False,
    allow_dirty: bool = False,
    start_ref: str = "",
    compare_ref: str | None = None,
    auto_commit: bool = True,
    hint: str = "",
) -> Workspace:
    """A feature branch of `project_id`: a checkout, and the row that gives it
    a conversation.

    `name` is the label people read ("add some Feature"); `branch` is the git
    branch ("feat/abc"). Left out, a conventional `<type>/<topic>` name is
    derived from the label (or `hint`, the task prompt) only when that can be
    done faithfully; otherwise the call is refused and asks for a name, rather
    than creating a meaningless one."""
    if not name.strip():
        raise BranchError("브랜치 이름이 필요하다.")
    project = await get_workspace(pool, project_id)
    if project is None:
        raise BranchError(
            f"워크스페이스 「{project_id}」를 찾을 수 없습니다. 삭제된 브랜치의 "
            "대화이거나 워크스페이스 등록에 실패했을 수 있습니다. "
            "사이드바에서 존재하는 워크스페이스를 다시 열어 주세요."
        )
    if project.conversation_of:
        project = await get_workspace(pool, project.conversation_of)
        if project is None:
            raise NoSuchBranch("작업 공간이 없습니다.")
    if project.parent_id is not None and not allow_nested:
        raise BranchError("브랜치 아래에는 브랜치를 만들 수 없다. 한 단계까지다.")

    explicit = (branch or "").strip() or None
    generated = "" if explicit else suggest_branch_name(name, hint) or ""
    if not explicit and not generated:
        raise BranchError(NAME_REQUIRED)
    slug, checkout = await _create_checkout(
        project.path, branches.slug_for(name), branch_name=explicit,
        generated_name=generated,
        allow_dirty=allow_dirty or bool(start_ref), start_ref=start_ref,
        auto_commit=auto_commit,
    )
    try:
        branch = await create_workspace(
            pool,
            name=name,
            path=checkout.path,
            parent_id=project.id,
            branch=checkout.branch,
            base_branch=checkout.base_branch,
            # Scoped to the project, so "auth" under two projects is two rows.
            compare_ref=start_ref if compare_ref is None else compare_ref,
            workspace_id=f"{project.id}{BRANCH_ID_SEPARATOR}{slug}",
        )
    except Exception:
        # A row that never landed must not leave a checkout nobody can reach.
        with contextlib.suppress(Exception):
            await branches.remove(checkout, force=True)
        raise

    # Seeded, not inherited: a branch whose prompt changes when the project's
    # does is harder to reason about than one that was given a copy. Container
    # settings are deliberately not copied — see the spec.
    prompt = project.system_prompt
    if prompt:
        await set_workspace_system_prompt(pool, branch.id, prompt)
    if icon:
        await set_workspace_icon(pool, branch.id, icon)
    return await get_workspace(pool, branch.id) or branch


async def _create_checkout(
    project_path: str, slug: str, *, branch_name: Optional[str] = None,
    generated_name: str = "",
    allow_dirty: bool = False,
    start_ref: str = "",
    auto_commit: bool = True,
) -> tuple[str, BranchCheckout]:
    """The checkout, and the slug it ended up with.

    The id is de-duplicated by `_unique_id`, but the checkout path is the slug
    itself, so the slug has to be de-duplicated too — otherwise a second
    branch is refused for a name its user never used. The first failure that
    is not a collision is raised as it is.

    A git branch name the caller *chose* is never de-duplicated: silently
    creating `feat/abc-2` for someone who asked for `feat/abc` is worse than
    telling them the name is taken. A name ANA derived is different: it gets a
    short numeric suffix (`feat/abc-2`) the same way the directory slug does."""
    if start_ref:
        await branches.resolve_commit(project_path, start_ref)
    if branch_name:
        return slug, await branches.create(
            project_path, slug, branch_name=branch_name, allow_dirty=allow_dirty,
            start_ref=start_ref, auto_commit=auto_commit,
        )
    for suffix in range(1, 100):
        candidate = slug if suffix == 1 else f"{slug}-{suffix}"
        generated = generated_name and (
            generated_name if suffix == 1 else f"{generated_name}-{suffix}"
        )
        try:
            return candidate, await branches.create(
                project_path, candidate, branch_name=generated or None, allow_dirty=allow_dirty,
                start_ref=start_ref, auto_commit=auto_commit,
            )
        except BranchError:
            # A collision is the only reason to try the next name. Anything
            # else — not a repository, no commits — fails the same way for
            # every candidate, so ask once whether this is a collision at all.
            if await branches.can_branch(
                project_path,
                allow_dirty=allow_dirty or (auto_commit and not start_ref),
            ) != "":
                raise
    raise BranchError(f"「{slug}」로 쓸 수 있는 이름을 찾지 못했다.")


async def _branch_and_project(
    pool: AsyncConnectionPool, branch_id: str
) -> tuple[Workspace, Workspace]:
    branch = await get_workspace(pool, branch_id)
    if branch is None:
        raise NoSuchBranch("그런 브랜치가 없다.")
    if branch.parent_id is None:
        # A real workspace, just not a branch — something the caller can fix,
        # which is not what "no such thing" says.
        raise BranchError("브랜치가 아니라 프로젝트다. 머지할 브랜치를 골라라.")
    project = await get_workspace(pool, branch.parent_id)
    if project is None:
        raise BranchError("이 브랜치의 프로젝트가 없다.")
    return branch, project


async def merge_branch(
    pool: AsyncConnectionPool, branch_id: str, *, commit_project: bool = False,
    verify_commands: tuple[str, ...] = (),
) -> MergeOutcome:
    branch, project = await _branch_and_project(pool, branch_id)
    return await branches.merge_into_project(
        checkout_for(project, branch),
        f"ANA: 「{branch.name}」 브랜치 작업",
        commit_project=commit_project, verify_commands=verify_commands,
    )


async def prepare_delegated_branch(
    pool: AsyncConnectionPool, branch_id: str, title: str
) -> MergeOutcome:
    branch, project = await _branch_and_project(pool, branch_id)
    tree = branches._as_worktree(checkout_for(project, branch))
    return await branches.prepare_worktree(tree, f"ANA delegate: {title}")


async def finish_delegated_branch(
    pool: AsyncConnectionPool, branch_id: str, title: str, *, commit_project: bool = False,
    verify_commands: tuple[str, ...] = (),
) -> MergeOutcome:
    """Merge on the lead's explicit request, then retire the branch and keep its turns."""
    branch, project = await _branch_and_project(pool, branch_id)
    checkout = checkout_for(project, branch)
    prepared = await branches.prepare_worktree(branches._as_worktree(checkout), f"ANA delegate: {title}")
    if prepared.status not in ("ready", "empty"):
        return prepared
    outcome = await branches.merge_into_project(
        checkout, f"ANA delegate: {title}", commit_project=commit_project,
        verify_commands=verify_commands,
    )
    outcome = replace(outcome, commit=prepared.commit)
    if outcome.status not in ("merged", "empty"):
        return outcome
    async with worktrees.merge_lock_for(checkout.path):
        current = await worktrees.current_branch(checkout.path)
        code, dirty = await worktrees.git("status", "--porcelain", cwd=checkout.path)
        ancestor, _ = await worktrees.git(
            "merge-base", "--is-ancestor", checkout.branch, "HEAD", cwd=project.path
        )
        if current != checkout.branch or code != 0 or dirty.strip() or ancestor != 0:
            return MergeOutcome(status="failed", detail="병합 후 브랜치가 변경되어 보존했습니다.")
        # The branch checkout is going away. Keep its conversation reachable in
        # the originating workspace, tagged with the original thread id.
        async with pool.connection() as conn:
            await conn.execute(
                """UPDATE turns SET thread_id = %s,
                          meta = coalesce(meta, '{}'::jsonb) ||
                                 jsonb_build_object('delegated_branch', %s::text)
                   WHERE thread_id = %s""",
                (project.id, branch.id, branch.id),
            )
        await delete_branch(pool, branch_id, purge=False)
    return outcome


async def delete_branch(
    pool: AsyncConnectionPool,
    branch_id: str,
    *,
    force: bool = False,
    purge: bool = True,
) -> None:
    """Removes the checkout, the git branch, and the row — with its
    conversation unless `purge` is false. Refuses while the branch holds
    unmerged commits, unless forced: that branch is the only copy of that
    work."""
    branch, project = await _branch_and_project(pool, branch_id)
    if branch.checkout_ownership == "branch":
        await branches.remove(checkout_for(project, branch), force=force)
    elif branch.checkout_ownership == "worktree":
        code, output = await worktrees.git("worktree", "remove", branch.path, cwd=project.path)
        if code:
            raise BranchError(output[-500:] or "워크트리를 분리하지 못했습니다.")
    await forget_workspace(pool, branch_id, purge=purge)


async def delete_project_branches(pool: AsyncConnectionPool, project_id: str) -> None:
    """Takes a project's branches with it.

    Forced: the user is deleting the whole project, and the branches are part
    of what they are deleting — refusing over unmerged commits here would
    leave rows pointing at a project that no longer exists. A checkout that is
    already gone is not an error; the row still has to go."""
    for branch in await list_branches(pool, project_id):
        with contextlib.suppress(Exception):
            await delete_branch(pool, branch.id, force=True)
        if await get_workspace(pool, branch.id) is not None:
            await forget_workspace(pool, branch.id)


async def branch_capability(
    pool: AsyncConnectionPool, workspace_id: str
) -> tuple[bool, str]:
    """Whether this workspace can host branches, and why not when it cannot."""
    workspace = await get_workspace(pool, workspace_id)
    if workspace is None:
        return False, "그런 워크스페이스가 없다."
    if workspace.parent_id is not None:
        return False, "브랜치 아래에는 브랜치를 만들 수 없다. 한 단계까지다."
    # Creating a branch commits a dirty checkout first, so uncommitted work
    # is not a reason to hide the branch action.
    reason = await branches.can_branch(workspace.path, allow_dirty=True)
    return (reason == ""), reason
