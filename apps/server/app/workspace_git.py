"""Git review and checkout operations scoped to a registered workspace."""
import asyncio
import contextlib
import os
import re
import signal
from pathlib import Path

from fastapi import HTTPException

from apps.server.app.github_credentials import GITHUB_CREDENTIAL_CONFIG, GITHUB_TOKEN_NAMES, github_credentials

from packages.orchestrator import branches, worktrees
from packages.orchestrator.workspaces import create_workspace, list_branches

PATCH_LIMIT = 512 * 1024
PULL_ENV = {"LC_ALL": "C", "LANGUAGE": ""}


def github_url(value: str) -> str:
    value = value.strip()
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)([A-Za-z0-9_-][A-Za-z0-9_.-]*)/([A-Za-z0-9_.-]+?)(?:\.git)?/?", value)
    if not match or match.group(2) in (".", ".."):
        raise HTTPException(422, "GitHub 저장소 HTTPS 또는 SSH 주소를 입력하세요 (토큰 제외).")
    return value


async def git(path: str, *args: str, allowed=(0,), limit=PATCH_LIMIT,
              timeout: float = 45, env: dict | None = None, secret: str = "") -> str:
    """Read bounded output and treat a literal git path as a single pathspec."""
    inherited = {key: value for key, value in os.environ.items() if key not in GITHUB_TOKEN_NAMES}
    try:
        process = await asyncio.create_subprocess_exec(
            "git", "--literal-pathspecs", *args, cwd=path,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            env={**inherited, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", **(env or {})},
            start_new_session=True,
        )
    except OSError as exc:
        raise HTTPException(422, "등록된 Git 체크아웃을 열 수 없습니다.") from exc
    try:
        async with asyncio.timeout(timeout):
            output = bytearray()
            while chunk := await process.stdout.read(16384):
                output.extend(chunk)
                if len(output) > limit:
                    raise HTTPException(413, "Git 출력이 너무 큽니다.")
            code = await process.wait()
    except TimeoutError as exc:
        raise HTTPException(504, "Git 작업 시간이 초과됐습니다.") from exc
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            await process.wait()
    text = output.decode("utf-8", errors="replace")
    if code not in allowed:
        text = re.sub(r"(https?://)[^/\s]+@", r"\1[REDACTED]@", text, flags=re.IGNORECASE)
        if secret:
            text = text.replace(secret, "[REDACTED]")
        raise HTTPException(409, text.strip()[-1200:] or "Git 작업을 완료하지 못했습니다.")
    return text


async def authenticated_git(path: str, *args: str, token: str = "", remote: str = "origin") -> str:
    options = ("--push", "--all") if args[0] == "push" else ()
    urls = (await git(path, "remote", "get-url", *options, remote)).splitlines()
    if len(urls) != 1:
        raise HTTPException(409, "Git 작업에는 원격 대상 주소가 하나만 필요합니다.")
    origin = urls[0].strip()
    try:
        github_url(origin)
        is_github = origin.startswith("https://github.com/")
    except HTTPException:
        is_github = False
    pull_options = {"env": PULL_ENV} if args[0] == "pull" else {}
    if not is_github:
        return await git(path, *args, timeout=300, secret=token, **pull_options)
    try:
        with github_credentials(origin, token) as environment:
            config = GITHUB_CREDENTIAL_CONFIG if token else ()
            return await git(path, *config, *args, timeout=300, secret=token,
                             env={**environment, **pull_options.get("env", {})})
    except HTTPException as exc:
        detail = str(exc.detail).replace(token, "[REDACTED]") if token else str(exc.detail)
        if "terminal prompts disabled" in detail or "Authentication failed" in detail:
            detail = ("GitHub 토큰의 저장소 접근 권한과 만료 상태를 확인하세요." if token else
                      "GitHub 인증이 필요합니다. 워크스페이스 추가의 GitHub 저장소 탭에서 토큰을 연결하세요.")
        raise HTTPException(exc.status_code, detail) from exc


def relative_path(path: str) -> str:
    file = Path(path)
    if not file.parts or file.is_absolute() or any(part in (".git", "..") for part in file.parts) or "\x00" in path:
        raise HTTPException(400, "체크아웃 안의 파일 경로가 필요합니다.")
    return file.as_posix()


async def checkout_options(path: str) -> dict:
    worktree_text, refs_text, current = await asyncio.gather(
        git(path, "worktree", "list", "--porcelain", "-z"),
        git(path, "for-each-ref", "--format=%(refname)%09%(refname:short)%09%(objectname)",
            "refs/heads", "refs/remotes", "refs/tags"),
        worktrees.current_branch(path),
    )
    worktree_entries = []
    for record in worktree_text.split("\0\0"):
        fields = dict(field.split(" ", 1) for field in record.split("\0") if " " in field)
        if "worktree" in fields and "prunable" not in fields and Path(fields["worktree"]).is_dir():
            worktree_entries.append({
                "path": fields["worktree"], "commit": fields.get("HEAD", ""),
                "branch": fields.get("branch", "").removeprefix("refs/heads/"),
            })
    refs = [{"ref": ref, "name": name, "commit": sha}
            for line in refs_text.splitlines() if line.count("\t") == 2
            for ref, name, sha in [line.split("\t")]]
    return {"refs": refs, "worktrees": worktree_entries, "branch": current}


async def import_checkout(pool, project, mode: str, source: str, name: str):
    options = await checkout_options(project.path)
    local = next((entry for entry in options["refs"] if entry["ref"] == source
                  and source.startswith("refs/heads/")), None)
    if mode == "branch" and local is None:
        raise HTTPException(422, "등록할 로컬 브랜치를 선택하세요.")
    existing = next((entry for entry in options["worktrees"] if (
        entry["path"] == source if mode == "worktree" else entry["branch"] == local["name"]
    )), None)
    path = existing["path"] if existing else ""
    branch = existing["branch"] if existing else local["name"] if local else ""
    if not path and not local:
        raise HTTPException(404, "이 저장소의 워크트리를 찾을 수 없습니다.")
    if path and Path(path).resolve() == Path(project.path).resolve():
        return project

    async with worktrees.merge_lock_for(project.path):
        for item in await list_branches(pool, project.id):
            if (path and Path(item.path).resolve() == Path(path).resolve()) or (branch and item.branch == branch):
                return item
        if not existing:
            folder = Path(project.path) / branches.BRANCHES_DIRNAME / branches.slug_for(branch)
            if not folder.resolve().is_relative_to(Path(project.path).resolve()):
                raise HTTPException(422, "워크트리 폴더가 프로젝트 경로를 벗어납니다.")
            if folder.exists():
                raise HTTPException(409, "같은 이름의 체크아웃 폴더가 있습니다.")
            folder.parent.mkdir(parents=True, exist_ok=True)
            await worktrees._exclude_worktrees(project.path)
            await git(project.path, "worktree", "add", "--", str(folder), branch)
            path = str(folder)
        try:
            return await create_workspace(
                pool, name=name or branch or Path(path).name, path=path,
                parent_id=project.id, branch=branch, base_branch=options["branch"] or "",
                checkout_ownership="external" if existing else "worktree",
                workspace_id=f"{project.id}--{branches.slug_for(branch or path)}",
            )
        except Exception:
            if not existing:
                with contextlib.suppress(HTTPException):
                    await git(project.path, "worktree", "remove", path)
            raise


async def base_commit(workspace, ref: str) -> str:
    try:
        commit = await branches.resolve_commit(workspace.path, ref or "HEAD")
    except branches.BranchError as exc:
        raise HTTPException(422, str(exc)) from exc
    return (await git(workspace.path, "merge-base", commit, "HEAD")).strip()


async def changes(workspace, mode: str, ref: str = "") -> dict:
    root = workspace.path
    if mode == "working":
        raw = await git(root, "status", "--porcelain=v1", "--no-renames", "-z", "--untracked-files=all")
        files = [{"path": row[3:], "index": row[0], "working": row[1]}
                 for row in raw.split("\0") if len(row) >= 4]
        return {"files": files, "base": "", "branch": await worktrees.current_branch(root)}
    start = await base_commit(workspace, ref or workspace.compare_ref or workspace.base_branch)
    raw = await git(root, "diff", "--name-status", "--no-renames", "-z", start, "HEAD", "--")
    fields = raw.rstrip("\0").split("\0") if raw else []
    return {"files": [{"path": fields[i + 1], "index": "", "working": fields[i]}
                      for i in range(0, len(fields) - 1, 2)],
            "base": start, "branch": await worktrees.current_branch(root)}


async def patch(workspace, path: str, mode: str, ref: str) -> dict:
    path = relative_path(path)
    args = ("diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames")
    if mode == "base":
        start = await base_commit(workspace, ref or workspace.compare_ref or workspace.base_branch)
        text = await git(workspace.path, *args, start, "HEAD", "--", path)
    elif mode == "staged":
        text = await git(workspace.path, *args, "--cached", "--", path)
    else:
        pending = await changes(workspace, "working")
        entry = next((item for item in pending["files"] if item["path"] == path), None)
        if entry and entry["index"] == "?":
            root = Path(workspace.path).resolve()
            candidate = root / path
            if candidate.is_symlink() or not candidate.resolve().is_relative_to(root):
                raise HTTPException(422, "심볼릭 링크의 대상을 비교할 수 없습니다.")
            text = await git(workspace.path, *args, "--no-index", "--", "/dev/null", path, allowed=(0, 1))
        else:
            text = await git(workspace.path, *args, "HEAD", "--", path)
    return {"path": path, "patch": text}


async def git_action(workspace, action: str, path: str, message: str, *, token: str = "") -> dict:
    root = workspace.path
    async with worktrees.merge_lock_for(root):
        if action in ("stage", "unstage"):
            path = relative_path(path)
            if action == "stage":
                await git(root, "add", "--", path)
            else:
                await git(root, "restore", "--staged", "--", path)
            return {"path": path}
        if action == "commit":
            if not message.strip():
                raise HTTPException(422, "커밋 메시지를 입력하세요.")
            await git(root, *worktrees.IDENTITY, "commit", "-m", message.strip())
            return {"commit": (await git(root, "rev-parse", "HEAD")).strip(), "message": message.strip()}
        if action == "fetch":
            await authenticated_git(root, "fetch", "--no-tags", "origin", token=token)
            return {"status": "원격 정보를 가져왔습니다."}
        if action == "pull":
            if (await changes(workspace, "working"))["files"]:
                raise HTTPException(409, "변경 사항을 먼저 커밋하거나 정리하세요. Pull은 깨끗한 작업 트리에서만 가능합니다.")
            branch = (await git(root, "symbolic-ref", "--quiet", "--short", "HEAD", allowed=(0, 1))).strip()
            if not branch:
                raise HTTPException(409, "현재 브랜치에 연결되어 있지 않습니다. 추적 브랜치가 설정된 로컬 브랜치에서 Pull을 다시 시도하세요.")
            remote = (await git(root, "config", "--get", f"branch.{branch}.remote", allowed=(0, 1))).strip() or "origin"
            args = ("pull", "--ff-only", "--no-autostash")
            try:
                if remote == ".":
                    await git(root, *args, env=PULL_ENV)
                else:
                    await authenticated_git(root, *args, token=token, remote=remote)
            except HTTPException as exc:
                if exc.status_code != 409:
                    raise
                lines = str(exc.detail).splitlines()
                # Git emits this C-locale fatal line only after fetching the pull
                # target and checking its ancestry. Tracking refs may be stale
                # if the fetch fails, so don't diagnose from them on any 409.
                if lines[-1:] == ["fatal: Not possible to fast-forward, aborting."]:
                    raise HTTPException(
                        409,
                        "로컬 브랜치와 방금 가져온 브랜치에 서로 다른 커밋이 있어 Pull을 중단했습니다. "
                        "로컬 커밋과 작업 파일은 그대로입니다. "
                        "같은 체크아웃에서 다시 Fetch하기 전에 git log --left-right --oneline HEAD...FETCH_HEAD 명령으로 양쪽 커밋을 확인하세요. "
                        "로컬 브랜치를 백업한 뒤 이력이 정상적으로 갈라진 경우 병합 또는 리베이스를 검토하세요. "
                        "원격 이력이 재작성된 경우 바로 병합하지 말고, 새 브랜치에 필요한 로컬 커밋만 옮기는 방법을 검토하세요.",
                    ) from exc
                if "There is no tracking information for the current branch." in lines:
                    raise HTTPException(409, "현재 브랜치에 추적 브랜치가 없습니다. 가져올 원격 브랜치를 확인하고 추적 대상으로 설정한 뒤 다시 시도하세요.") from exc
                if lines[-1:] == ["from the remote, but no such ref was fetched."]:
                    raise HTTPException(409, "설정된 추적 브랜치를 가져오지 못했습니다. 원격 브랜치가 존재하고 Fetch 대상에 포함되는지 확인하세요.") from exc
                raise
            return {"status": "Pull 완료", "commit": (await git(root, "rev-parse", "HEAD")).strip()}
        branch = await worktrees.current_branch(root)
        if not branch:
            raise HTTPException(422, "현재 체크아웃에 푸시할 브랜치가 없습니다.")
        await authenticated_git(root, "push", "--no-follow-tags", "--recurse-submodules=no", "--set-upstream",
                                "origin", f"HEAD:refs/heads/{branch}", token=token)
        return {"branch": branch, "commit": (await git(root, "rev-parse", "HEAD")).strip()}


async def search_files(workspace, query: str) -> list[str]:
    raw = await git(workspace.path, "ls-files", "-z", "--cached", "--others", "--exclude-standard",
                    limit=4 * 1024 * 1024)
    terms = query.casefold().split()
    root = Path(workspace.path)
    hits = [path for path in dict.fromkeys(raw.split("\0"))
            if path and all(term in path.casefold() for term in terms)]
    hits.sort(key=lambda path: (not any(term in Path(path).name.casefold() for term in terms),
                                len(path), path.casefold()))
    return [path for path in hits[:150] if (root / path).is_file()][:50]
