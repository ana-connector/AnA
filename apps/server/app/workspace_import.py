"""GitHub repository selection and authenticated workspace imports."""
import asyncio
import os
import shutil
import tempfile
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request

from apps.server.app.workspace_git import git, github_url
from apps.server.app.workspace_github import github
from packages.governance.secrets import load_secrets
from packages.governance.workspace import workspace_root
from packages.orchestrator.workspaces import create_workspace, list_workspaces

router = APIRouter()
_import_locks: dict[str, asyncio.Lock] = {}


def repository_name(url: str) -> str:
    value = github_url(url).rstrip("/")
    repo = value.removeprefix("https://github.com/").removeprefix("git@github.com:").removesuffix(".git")
    if repo.split("/")[-1] in ("", ".", ".."):
        raise HTTPException(422, "GitHub 저장소 이름을 확인하세요.")
    return repo


async def token_for(request: Request) -> str:
    names = ("ANA_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "GITHUB_PERSONAL_ACCESS_TOKEN")
    for name in names:
        if os.environ.get(name):
            return os.environ[name]
    secrets = await load_secrets(request.app.state.pool, request.app.state.secret_cipher, scope="global")
    values = {secret.name: secret.value for secret in secrets if secret.scope == "global"}
    return next((values[name] for name in names if values.get(name)), "")


def repository_info(item: dict) -> dict:
    return {
        "name": item["name"], "full_name": item["full_name"],
        "url": item["html_url"], "clone_url": item["clone_url"],
        "description": item.get("description") or "", "private": bool(item.get("private")),
        "default_branch": item.get("default_branch") or "", "empty": item.get("size") == 0,
    }


@router.get("/github/repositories")
async def repositories(request: Request, page: int = Query(1, ge=1, le=1000)) -> dict:
    token = await token_for(request)
    if not token:
        return {"connected": False, "repositories": [], "next_page": None}
    items = await github("GET", f"/user/repos?sort=updated&per_page=50&page={page}", authenticated=True, token=token)
    return {"connected": True, "repositories": [repository_info(item) for item in items],
            "next_page": page + 1 if len(items) == 50 else None}


async def existing_workspaces(pool, repo: str) -> list[dict]:
    """Inspect origins so projects registered before GitHub imports are included."""
    workspaces = await list_workspaces(pool, limit=1000)
    semaphore = asyncio.Semaphore(8)

    async def inspect(workspace):
        if workspace.get("parent_id") or workspace.get("conversation_of"):
            return None
        async with semaphore:
            try:
                origin = await git(workspace["path"], "config", "--get", "remote.origin.url", allowed=(0, 1))
                if not origin.strip() or repository_name(origin.strip()).lower() != repo.lower():
                    return None
                branch = (await git(workspace["path"], "branch", "--show-current")).strip()
            except HTTPException:
                return None
            return {"id": workspace["id"], "name": workspace["name"], "path": workspace["path"],
                    "icon": workspace.get("icon") or "", "branch": branch, "archived": workspace.get("archived", False)}

    return [item for item in await asyncio.gather(*(inspect(workspace) for workspace in workspaces)) if item]


@router.get("/github/repository")
async def describe_repository(request: Request, url: str, page: int = Query(1, ge=1, le=1000)) -> dict:
    repo = repository_name(url)
    token = await token_for(request)
    data = await github("GET", f"/repos/{repo}", authenticated=True, token=token)
    try:
        branches = await github("GET", f"/repos/{repo}/branches?per_page=100&page={page}", authenticated=True, token=token)
    except HTTPException as exc:
        if exc.status_code != 409 or "empty" not in str(exc.detail).lower():
            raise
        branches = []
    return {**repository_info(data), "empty": not branches and page == 1, "branches": [branch["name"] for branch in branches],
            "next_page": page + 1 if len(branches) == 100 else None,
            "existing": await existing_workspaces(request.app.state.pool, data["full_name"])}


async def import_repository(request: Request, *, url: str, name: str, path: str | None,
                            branch: str = "", reuse_existing: bool = False) -> dict:
    repo = repository_name(url)
    lock = _import_locks.setdefault(repo.lower(), asyncio.Lock())
    async with lock:
        if reuse_existing:
            existing = await existing_workspaces(request.app.state.pool, repo)
            matching = next((item for item in existing if not branch or item["branch"] == branch), None)
            if matching:
                return {**matching, "reused": True}
        if path:
            destination = Path(path).expanduser()
            if not destination.is_absolute():
                raise HTTPException(422, "복제할 폴더는 절대 경로여야 합니다.")
        else:
            root = Path(workspace_root())
            root.mkdir(parents=True, exist_ok=True)
            destination = root / repo.split("/")[1]
            if destination.exists() or destination.is_symlink():
                destination = root / f"{repo.split('/')[1]}-{uuid.uuid4().hex[:8]}"
        if not destination.parent.is_dir():
            raise HTTPException(422, "복제할 폴더의 상위 폴더가 존재하지 않습니다.")
        try:
            destination.mkdir()
        except FileExistsError as exc:
            raise HTTPException(409, "복제할 폴더가 이미 있습니다. 다른 폴더를 선택하세요.") from exc
        except OSError as exc:
            raise HTTPException(422, "복제할 폴더를 만들 수 없습니다. 경로와 쓰기 권한을 확인하세요.") from exc
        try:
            token = await token_for(request)
            clone_url = f"https://github.com/{repo}.git" if token else github_url(url)
            arguments = ["clone"]
            if branch:
                # Git validates the ref; passing it as an option value keeps it literal.
                await git(str(destination.parent), "check-ref-format", "--branch", branch)
                arguments.extend(("--branch", branch))
            arguments.extend(("--", clone_url, str(destination)))
            with tempfile.TemporaryDirectory(prefix="ana-github-") as directory:
                environment = {}
                if token:
                    askpass = Path(directory) / "askpass"
                    askpass.write_text('#!/bin/sh\ncase "$1" in\n*Username*) printf "%s\\n" x-access-token ;;\n*) printf "%s\\n" "$ANA_GIT_PASSWORD" ;;\nesac\n')
                    askpass.chmod(0o700)
                    environment = {"GIT_ASKPASS": str(askpass), "ANA_GIT_PASSWORD": token}
                try:
                    await git(str(destination.parent), "-c", "credential.helper=", *arguments,
                              timeout=300, env=environment)
                except HTTPException as exc:
                    detail = str(exc.detail).replace(token, "[REDACTED]") if token else str(exc.detail)
                    raise HTTPException(exc.status_code, f"저장소를 복제하지 못했습니다. {detail}") from exc
            workspace = await create_workspace(request.app.state.pool, name=name.strip() or repo.split("/")[1], path=str(destination))
            return {**workspace.as_dict(), "reused": False}
        except BaseException:
            await asyncio.shield(asyncio.to_thread(shutil.rmtree, destination, True))
            raise
