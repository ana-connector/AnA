"""Feature branches: a long-lived checkout, with its own lead agent.

A workspace is one folder and one lead agent, which is one line of work. Two
features at once meant two workspaces pointing at two copies of the same
project, with nothing to say they were related. A project can now hold feature
branches instead: each is a git worktree under `.ana/branches/`, on its own
branch, driven by its own conversation.

This is not `worktrees.py`. That module gives each *sub-agent of one turn* a
checkout and merges it back before the turn ends; the checkouts are plumbing
the user never sees. A branch checkout lives until the user deletes it, is
merged by an explicit action, and has a workspace row and a conversation of
its own. They share the git plumbing (`worktrees.git`, `worktrees.IDENTITY`)
and nothing else — including the branch prefix, so nothing that lists branches
can mistake one for the other.

Two decisions worth stating, because neither is obvious:

- **A conflict is reproduced in the branch, never left in the project.** The
  merge runs in the project checkout; when it conflicts, it is aborted there
  and re-run the other way round *inside the branch*, which is left with the
  markers. The branch's lead agent is confined by the gate to its own
  checkout, so a conflict described to it in prose — with `--abort` having
  erased every trace — is a task it has no way to carry out. Markers in files
  it owns are the only form of the problem it can act on, and main is never
  the tree left broken.
- **A branch is cut from the project's current state.** When a branch is
  created from the current checkout and the project has uncommitted changes,
  ANA commits those changes on the project first, then creates the separate
  worktree from that commit. Cutting from the stale HEAD used to leave the
  branch missing the work the user had just done in the project.
- **A dirty project does not merge by default.** Main's lead agent edits the
  project folder directly and ANA does not commit for it during a merge, so
  the tree can be dirty by the time a branch comes back. Refusing outright
  would reject almost every real merge; committing someone's half-finished
  work without being asked is the other wrong answer. So: refused, with
  `commit_project` for the caller who has asked the user.
"""
import hashlib
import os
import shutil
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from packages.orchestrator import worktrees
from packages.orchestrator.branch_names import suggest_branch_name
from packages.orchestrator.workspaces import slugify

BRANCHES_DIRNAME = os.path.join(".ana", "branches")
# What branches were called before they got conventional names. New branches
# no longer use it; existing `ana/branch/*` rows are ordinary branches whose
# name is stored on the row, so nothing needs to recognise the prefix.
BRANCH_PREFIX = "ana/branch"


NAME_REQUIRED = (
    "읽을 수 있는 Git 브랜치 이름을 만들지 못했다. 요청 내용을 설명하는 "
    "<type>/<kebab-case> 영어 이름을 직접 지정해야 한다 (예: feat/config-ui-improve, fix/docs-bugs)."
)


class BranchError(RuntimeError):
    """Something the user can fix, said in the words they will read."""


def enabled() -> bool:
    """ANA_BRANCHES=off puts a deployment back to one lead agent per folder.

    Branches change what a workspace *is*, so a deployment that does not want
    them needs a way to say so without the feature having to be removed. Read
    per call rather than at import, as `worktrees.enabled()` is, so it can be
    flipped without restarting the server.

    Off hides the control rather than breaking it: `can_branch` answers with
    the reason, so the API refuses with it and the sidebar's button carries it
    as its tooltip. Branches that already exist keep working — they are
    ordinary workspace rows, and taking their conversations away because a
    flag changed would be the wrong kind of off."""
    return os.environ.get("ANA_BRANCHES", "on").lower() != "off"


@dataclass(frozen=True)
class BranchCheckout:
    """One branch's checkout, and where it merges back to."""

    path: str
    branch: str
    base_branch: str
    project: str


@dataclass(frozen=True)
class MergeOutcome:
    """`status` is one of:

    ready      — the worker commit is ready for the lead to merge
    merged     — the branch is in the project now
    empty      — the branch has nothing the project does not already have
    dirty      — the project has uncommitted changes; retry with commit_project
    moved      — the project checkout is no longer on the branch's base branch
    missing    — the branch's checkout is gone from disk
    conflict   — aborted in the project, markers left in the branch for its agent
    unresolved — the branch is still mid-conflict; nothing was merged
    failed     — git refused for some other reason; nothing was touched
    """

    status: str
    detail: str = ""
    paths: tuple[str, ...] = ()
    commit: str = ""
    retired: bool = False
    retirement_error: str = ""


async def prepare_worktree(tree: worktrees.Worktree, message: str) -> MergeOutcome:
    """Save the worker's changes on its branch and identify what the lead can merge."""
    async with worktrees.merge_lock_for(tree.path):
        current = await worktrees.current_branch(tree.path)
        if current != tree.branch:
            return MergeOutcome(
                status="moved",
                detail=f"작업 체크아웃이 「{current or 'HEAD 분리'}」에 있습니다. "
                       f"지정된 「{tree.branch}」 브랜치와 체크아웃을 보존했습니다.",
            )
        unresolved = await conflicted_paths(tree.path)
        if unresolved:
            return MergeOutcome(status="unresolved", detail="작업 브랜치에 해결되지 않은 충돌이 있습니다.",
                                paths=unresolved)
        code, status = await worktrees.git("status", "--porcelain", cwd=tree.path)
        if code != 0:
            return MergeOutcome(status="failed", detail="작업 브랜치의 Git 상태를 읽지 못했습니다.")
        if status.strip() and not await worktrees.commit(tree, message):
            return MergeOutcome(status="failed", detail="작업 변경을 커밋하지 못했습니다.")
        code, head = await worktrees.git("rev-parse", "HEAD", cwd=tree.path)
        if code != 0:
            return MergeOutcome(status="failed", detail="작업 커밋을 확인하지 못했습니다.")
        ancestor, _ = await worktrees.git(
            "merge-base", "--is-ancestor", head, f"refs/heads/{tree.base_branch}", cwd=tree.path
        )
        if ancestor == 0:
            return MergeOutcome(status="empty", detail="병합할 변경 사항이 없습니다.")
        if ancestor == 1:
            return MergeOutcome(status="ready", commit=head)
        return MergeOutcome(status="failed", detail="작업 커밋과 대상 브랜치를 비교하지 못했습니다.", commit=head)


def task_branch_notice(branch: str, workspace_id: str, prepared: dict) -> str:
    notice = f"[ANA] 작업 브랜치: {branch}"
    if workspace_id:
        notice += f" (워크스페이스: {workspace_id})"
    notice += "."
    if prepared.get("status") == "ready":
        return f"{notice} 작업 커밋: {prepared['commit']}. 리드 검토 및 병합 대기."
    if prepared.get("status") == "empty":
        return f"{notice} 병합할 변경 사항이 없습니다."
    return f"{notice} 브랜치를 보존했습니다."


def slug_for(name: str) -> str:
    """A folder- and branch-safe slug for a branch name.

    `slugify` keeps only `[a-z0-9._-]`, so a Korean name — which is what this
    UI is written in — survives as nothing at all and every branch of a
    project would be called "branch". A short digest of the name keeps them
    apart, and keeps the same name mapping to the same slug."""
    slug = slugify(name, fallback="")
    if slug:
        return slug
    digest = hashlib.sha256(name.strip().encode("utf-8")).hexdigest()[:8]
    return f"branch-{digest}"


def _derived_name(slug: str) -> str:
    """The branch for a checkout slug nobody named a branch for, or "" when the
    slug says nothing (a digest slug like `branch-1a2b3c4d`)."""
    return suggest_branch_name(slug.replace("-", " ")) or ""


async def can_branch(project_path: str, *, allow_dirty: bool = False) -> str:
    """"" when the project can host branches, otherwise why it cannot.

    A sentence rather than a boolean: every caller — the API, the UI's
    disabled button — has to tell the user which of these it is."""
    if not enabled():
        return "이 배포에서는 브랜치 기능이 꺼져 있다 (ANA_BRANCHES=off)."
    if shutil.which("git") is None:
        return "이 서버에 git이 없다. 브랜치는 git 워크트리로 만든다."
    if not await worktrees.is_git_workspace(project_path):
        return "git 저장소가 아니다. 브랜치를 만들려면 폴더가 git 저장소여야 한다."
    code, _ = await worktrees.git("rev-parse", "--verify", "HEAD", cwd=project_path)
    if code != 0:
        return "커밋이 하나도 없다. 브랜치는 커밋에서 갈라져 나온다."
    if await worktrees.current_branch(project_path) is None:
        return "HEAD가 분리된 상태다. 돌아갈 브랜치가 없으면 머지할 곳도 없다."
    code, dirty = await worktrees.git(
        "status", "--porcelain", "--untracked-files=all", cwd=project_path,
        separate_stderr=True,
    )
    if code != 0:
        return "프로젝트의 Git 상태를 읽지 못했다."
    if dirty.strip() and not allow_dirty:
        return (
            "프로젝트에 아직 커밋하지 않은 파일이 있다. Git 브랜치는 커밋에서 갈라지므로 "
            "현재 파일을 브랜치에 포함하려면 프로젝트에서 먼저 커밋해야 한다. "
            f"검사한 경로: {project_path}\nGit 상태:\n{dirty[:4000]}"
        )
    return ""


async def valid_branch_name(project_path: str, name: str) -> str:
    """"" when git would accept `name` as a branch, otherwise why not.

    Asked of git rather than reimplemented: the rules (no `..`, no trailing
    `.lock`, no control characters, and a dozen more) live in
    `git check-ref-format`, and a second copy of them would drift."""
    code, _ = await worktrees.git(
        "check-ref-format", "--branch", name, cwd=project_path
    )
    if code != 0:
        return (
            f"「{name}」은 git 브랜치 이름으로 쓸 수 없다. 공백과 `..`, `~`, `^`, "
            "`:`, `?`, `*`, `[`, 끝의 `.lock` 같은 것은 git이 거부한다."
        )
    return ""


async def resolve_commit(path: str, ref: str) -> str:
    code, value = await worktrees.git(
        "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}", cwd=path
    )
    if code != 0 or not re.fullmatch(r"[0-9a-f]{40,64}", value):
        raise BranchError("커밋 또는 브랜치를 찾을 수 없습니다.")
    return value


async def create(
    project_path: str, slug: str, *, branch_name: Optional[str] = None,
    allow_dirty: bool = False, start_ref: str = "", auto_commit: bool = True,
) -> BranchCheckout:
    """A new checkout for one feature branch, under the project.

    `slug` names the checkout's directory; `branch_name` is the git branch,
    which the user may choose (`feat/abc`) rather than have derived from a
    label. Left out, a conventional `<type>/<topic>` name is derived from the
    slug. Two names on purpose: a label is for people and reads in their own
    language, a branch name is for git and has to survive its rules.

    With `auto_commit` and no explicit `start_ref`, uncommitted project
    changes are committed first so the separate worktree starts from the
    state the user is actually looking at. An explicit `start_ref` is a
    request for that commit, not the working tree, so it is left untouched."""
    dirty_ok = allow_dirty or (auto_commit and not start_ref)
    reason = await can_branch(project_path, allow_dirty=dirty_ok)
    if reason:
        raise BranchError(reason)

    base = await worktrees.current_branch(project_path)
    branch = (branch_name or "").strip() or _derived_name(slug)
    if not branch:
        raise BranchError(NAME_REQUIRED)
    invalid = await valid_branch_name(project_path, branch)
    if invalid:
        raise BranchError(invalid)
    path = Path(project_path) / BRANCHES_DIRNAME / slug

    if not path.resolve().is_relative_to(Path(project_path).resolve()):
        raise BranchError("워크트리 폴더가 프로젝트 경로를 벗어납니다.")
    if path.exists():
        raise BranchError(f"「{slug}」 체크아웃이 이미 있다: {path}")
    code, _ = await worktrees.git("rev-parse", "--verify", branch, cwd=project_path)
    if code == 0:
        raise BranchError(f"「{branch}」 브랜치가 이미 있다. 다른 이름을 써라.")

    if auto_commit and not start_ref:
        code, dirty = await worktrees.git(
            "status", "--porcelain", "--untracked-files=all", cwd=project_path,
            separate_stderr=True,
        )
        if code != 0:
            raise BranchError("프로젝트의 Git 상태를 읽지 못했다.")
        if dirty.strip():
            landed, output = await _commit_working_tree(
                project_path, f"ANA: 브랜치 「{branch}」 전 작업 저장"
            )
            if not landed:
                raise BranchError(
                    "브랜치를 만들기 전에 프로젝트의 변경사항을 커밋하지 못했다: "
                    f"{output[-500:]}"
                )
    start = await resolve_commit(project_path, start_ref or "HEAD")

    path.parent.mkdir(parents=True, exist_ok=True)
    await worktrees._exclude_worktrees(project_path)
    # -b, not -B: -B resets an existing branch, which would take a live
    # checkout out from under whoever is working in it.
    code, output = await worktrees.git(
        "worktree", "add", "-b", branch, str(path), start, cwd=project_path
    )
    if code != 0:
        raise BranchError(f"워크트리를 만들지 못했다: {output[-500:]}")
    return BranchCheckout(
        path=str(path), branch=branch, base_branch=base or "", project=project_path
    )


async def merge_into_project(
    checkout: BranchCheckout, message: str, *, commit_project: bool = False,
    verify_commands: tuple[str, ...] = (), require_clean: bool = False,
) -> MergeOutcome:
    """Brings the branch's work into the project checkout.

    Takes the branch's merge lock and then the project's, always in that
    order. The branch's own sub-agent workers merge into its tree under the
    branch lock, and nothing anywhere takes the project lock first, so a fixed
    order cannot deadlock."""
    if not os.path.isdir(checkout.path):
        return MergeOutcome(status="missing", detail=checkout.path)

    async with worktrees.merge_lock_for(checkout.path):
        async with worktrees.merge_lock_for(checkout.project):
            on = await worktrees.current_branch(checkout.project)
            if on != checkout.base_branch:
                return MergeOutcome(
                    status="moved",
                    detail=f"프로젝트 체크아웃이 「{on or 'HEAD 분리'}」에 있다. "
                    f"이 브랜치는 「{checkout.base_branch}」로만 머지된다.",
                )
            worker_branch = await worktrees.current_branch(checkout.path)
            if worker_branch != checkout.branch:
                return MergeOutcome(
                    status="moved",
                    detail=f"작업 체크아웃이 「{worker_branch or 'HEAD 분리'}」에 있습니다. "
                           f"지정된 「{checkout.branch}」 브랜치로 돌아온 뒤 병합할 수 있습니다.",
                )

            # Before anything is committed anywhere. A branch left mid-conflict
            # by an earlier attempt must not be committed as it stands:
            # `git add -A` marks a conflicted file resolved with its markers
            # still in it, and the merge that follows would put `<<<<<<<` in
            # the project.
            unresolved = await conflicted_paths(checkout.path)
            if unresolved:
                return MergeOutcome(
                    status="unresolved",
                    detail="이 브랜치에 아직 해결되지 않은 충돌이 있다.",
                    paths=unresolved,
                )

            if require_clean and not await clean_checkout(checkout.path):
                return MergeOutcome(status="failed", detail="작업 브랜치에 커밋하지 않은 변경이 있어 보존했습니다.")

            # Checked before the project is committed: "커밋하고 머지" that
            # cannot merge must not commit either.
            commit = ""
            if require_clean:
                code, commit = await worktrees.git("rev-parse", "HEAD", cwd=checkout.path)
                if code:
                    return MergeOutcome(status="failed", detail="작업 커밋을 확인하지 못했습니다.")
                ancestor, _ = await worktrees.git(
                    "merge-base", "--is-ancestor", commit, "HEAD", cwd=checkout.project,
                )
                if ancestor == 0:
                    return MergeOutcome(status="empty", commit=commit)
                if ancestor != 1:
                    return MergeOutcome(status="failed", detail="작업 커밋과 대상 브랜치를 비교하지 못했습니다.")
            elif not await _has_anything_to_merge(checkout):
                return MergeOutcome(status="empty")

            code, dirty = await worktrees.git(
                "status", "--porcelain", cwd=checkout.project
            )
            if code == 0 and dirty.strip():
                if not commit_project:
                    return MergeOutcome(status="dirty", detail=dirty[-2000:])
                landed, output = await _commit_project(checkout)
                if not landed:
                    # A refusing pre-commit hook leaves the tree dirty, and
                    # merging anyway fails in a way that reads like a conflict.
                    return MergeOutcome(status="dirty", detail=output[-2000:])

            if not require_clean:
                await worktrees.commit(_as_worktree(checkout), message)

            if verify_commands:
                from packages.orchestrator.verification import verify
                code, project_head = await worktrees.git("rev-parse", "HEAD", cwd=checkout.project)
                if code:
                    return MergeOutcome(status="failed", detail=project_head)
                code, output = await worktrees.git(
                    *worktrees.IDENTITY, "merge", "--no-edit", project_head.strip(), cwd=checkout.path,
                )
                if code:
                    conflicts = await conflicted_paths(checkout.path)
                    return MergeOutcome(status="conflict" if conflicts else "failed", detail=output[-2000:], paths=conflicts)
                code, tested_head = await worktrees.git("rev-parse", "HEAD", cwd=checkout.path)
                for command in verify_commands:
                    checked = await verify(command, checkout.path)
                    if not checked.ran or not checked.passed:
                        return MergeOutcome(status="failed", detail=f"통합 검증 실패: {checked.reason or checked.output}")
                code, after_check = await worktrees.git("rev-parse", "HEAD", cwd=checkout.path)
                dirty_code, dirty_after = await worktrees.git("status", "--porcelain", cwd=checkout.path)
                if code or dirty_code or after_check != tested_head or dirty_after.strip():
                    return MergeOutcome(status="failed", detail="통합 검증 중 코드가 변경되었습니다. 변경을 검토하고 다시 검증하세요.")
                if require_clean:
                    commit = tested_head

            code, output = await worktrees.git(
                *worktrees.IDENTITY, "merge", "--no-edit", "--no-ff", commit or checkout.branch,
                cwd=checkout.project,
            )
            if code == 0:
                reachable, _ = await worktrees.git(
                    "merge-base", "--is-ancestor", commit or checkout.branch, "HEAD",
                    cwd=checkout.project,
                )
                if reachable != 0:
                    return MergeOutcome(status="failed", detail="작업 커밋이 프로젝트 HEAD에 도달하지 못했습니다.")
                return MergeOutcome(status="merged", commit=commit)

            # Read before the abort erases it: a non-zero exit is not
            # necessarily a conflict. A timeout, a hook, a stale index.lock
            # all land here, and calling those a conflict sent the branch's
            # agent looking for markers that do not exist.
            project_conflicts = await conflicted_paths(checkout.project)
            await worktrees.git("merge", "--abort", cwd=checkout.project)
            if not project_conflicts:
                return MergeOutcome(status="failed", detail=output[-2000:])
            paths = await _reproduce_conflict_in_branch(checkout)
            return MergeOutcome(
                status="conflict", detail=output[-2000:], paths=paths or project_conflicts
            )


async def _has_anything_to_merge(checkout: BranchCheckout) -> bool:
    """Whether the branch holds work the project does not.

    Commits it is ahead by, or an uncommitted working tree that is about to
    become one. A base branch that cannot be compared counts as "something" —
    proceeding to a merge that fails honestly beats claiming there is nothing
    there."""
    code, dirty = await worktrees.git("status", "--porcelain", cwd=checkout.path)
    if code == 0 and dirty.strip():
        return True
    ahead = await unmerged_commits(checkout)
    return ahead is None or ahead > 0


async def clean_checkout(path: str) -> bool:
    code, dirty = await worktrees.git(
        "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none", cwd=path,
    )
    merging, _ = await worktrees.git("rev-parse", "--verify", "--quiet", "MERGE_HEAD", cwd=path)
    return code == 0 and not dirty and merging == 1


async def _commit_working_tree(project_path: str, message: str) -> tuple[bool, str]:
    """Commits everything in a checkout. False with git's output when it did
    not land as a clean commit."""
    code, output = await worktrees.git("add", "-A", cwd=project_path)
    if code != 0:
        return False, output
    code, output = await worktrees.git(
        *worktrees.IDENTITY, "commit", "-m", message, cwd=project_path,
    )
    if code != 0:
        return False, output
    code, remaining = await worktrees.git("status", "--porcelain", cwd=project_path)
    return (code == 0 and not remaining.strip()), output


async def _commit_project(checkout: BranchCheckout) -> tuple[bool, str]:
    """Commits the project's own uncommitted work. False with git's output
    when it did not land."""
    return await _commit_working_tree(
        checkout.project,
        f"ANA: {checkout.base_branch} 작업 저장 (머지 전)",
    )


async def conflicted_paths(path: str) -> tuple[str, ...]:
    """The paths a checkout has left in conflict, as git reports them."""
    code, names = await worktrees.git(
        "diff", "--name-only", "--diff-filter=U", cwd=path
    )
    if code != 0:
        return ()
    return tuple(line for line in names.splitlines() if line.strip())


async def _reproduce_conflict_in_branch(checkout: BranchCheckout) -> tuple[str, ...]:
    """Merges the base branch *into* the branch checkout and leaves it
    conflicted, so the branch's lead agent has markers to resolve.

    An already-conflicted checkout is left as it is: the agent is presumably
    partway through, and restarting its merge would throw that away."""
    code, _ = await worktrees.git(
        "rev-parse", "--verify", "MERGE_HEAD", cwd=checkout.path
    )
    if code != 0:
        await worktrees.git(
            *worktrees.IDENTITY, "merge", "--no-edit", checkout.base_branch,
            cwd=checkout.path,
        )
    return await conflicted_paths(checkout.path)


async def unmerged_commits(checkout: BranchCheckout) -> Optional[int]:
    """How many commits the branch has that its base does not, or None when
    git cannot say.

    None is not zero. `rev-list base..branch` fails whenever the base branch
    no longer resolves — renamed, deleted, the project moved — and answering
    "nothing unmerged" there let a delete drop the only copy of the work."""
    code, output = await worktrees.git(
        "rev-list", "--count", f"{checkout.base_branch}..{checkout.branch}",
        cwd=checkout.project,
    )
    if code != 0:
        return None
    try:
        return int(output.strip())
    except ValueError:
        return None


async def remove(checkout: BranchCheckout, *, force: bool = False) -> None:
    """Drops the checkout and the branch.

    Refuses while the branch holds commits the project does not: that branch
    is the only copy of that work, and deleting it is not recoverable."""
    if not force:
        code, dirty = await worktrees.git("status", "--porcelain", cwd=checkout.path)
        if code != 0:
            raise BranchError("브랜치의 Git 상태를 읽지 못해 삭제하지 않았습니다.")
        if dirty.strip():
            raise BranchError("브랜치에 커밋하지 않은 변경이 있어 삭제하지 않았습니다.")
        ahead = await unmerged_commits(checkout)
        if ahead is None:
            # Cannot tell is not permission. The guard protects the only copy
            # of the work, so it refuses rather than guessing.
            raise BranchError(
                f"이 브랜치를 「{checkout.base_branch}」와 비교할 수 없다 — 그 "
                "브랜치가 이름이 바뀌었거나 없어진 것 같다. 무엇을 잃는지 알 수 "
                "없으니 지우지 않았다. 확인하고 정말 버릴 거면 강제 삭제를 선택해라."
            )
        if ahead:
            raise BranchError(
                f"아직 「{checkout.base_branch}」에 없는 커밋이 {ahead}개 있다. "
                "머지하거나, 보관함에 넣거나, 정말 버릴 거면 강제 삭제를 선택해라."
            )
    code, output = await worktrees.git(
        "worktree", "remove", "--force", checkout.path, cwd=checkout.project
    )
    if code != 0:
        raise BranchError(f"브랜치 체크아웃을 삭제하지 못했습니다: {output[-500:]}")
    code, output = await worktrees.git("branch", "-D", checkout.branch, cwd=checkout.project)
    if code != 0:
        raise BranchError(f"브랜치 참조를 삭제하지 못했습니다: {output[-500:]}")
    await worktrees.git("worktree", "prune", cwd=checkout.project)


def _as_worktree(checkout: BranchCheckout) -> worktrees.Worktree:
    """`worktrees.commit` takes a Worktree, and committing a working tree is
    the same operation whoever owns it."""
    return worktrees.Worktree(
        path=checkout.path,
        branch=checkout.branch,
        base_branch=checkout.base_branch,
        workspace=checkout.project,
    )
