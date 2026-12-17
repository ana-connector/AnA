"""Workspace review, imports, development commands and GitHub context."""
import asyncio
import contextlib
import os
import uuid
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from apps.server.app import workspace_github as forge, workspace_git as git
from apps.server.app.workspace_import import token_for
from apps.server.app.workspace_dev_store import (
    read_settings, recent_activity, recent_tasks, record_activity, update_settings,
)
from apps.server.app.workspace_processes import PREVIEW_PORTS, check_key
from packages.orchestrator import worktrees
from packages.orchestrator.branch_store import create_branch, merge_branch
from packages.orchestrator.branches import BranchError
from packages.orchestrator.workspaces import create_conversation, get_workspace

router = APIRouter()


async def find_workspace(app, workspace_id: str, *, owner: bool = True):
    pool = app.state.pool
    workspace = await get_workspace(pool, workspace_id)
    if workspace and workspace.conversation_of and owner:
        workspace = await get_workspace(pool, workspace.conversation_of)
    if workspace is None:
        raise HTTPException(404, "작업 공간을 찾을 수 없습니다.")
    return workspace


def authorized(request: Request) -> bool:
    key = request.headers.get("x-ana-workspace-key", "")
    if not key:
        return False
    check_key(key)
    return True


def model_dict(model: BaseModel) -> dict:
    return model.model_dump(exclude_unset=True)


class Command(BaseModel):
    name: str = Field(min_length=1, max_length=60, pattern=r"^[\w .-]+$")
    command: str = Field(min_length=1, max_length=3000)
    port: int | None = None


class Settings(BaseModel):
    preview: str = Field(default="", max_length=2048)
    issue: int | None = Field(default=None, ge=1)
    pull: int | None = Field(default=None, ge=1)
    commands: list[Command] = Field(default_factory=list, max_length=20)


class Checkout(BaseModel):
    mode: Literal["branch", "worktree", "pull"]
    source: str = Field(min_length=1, max_length=4096)
    name: str = Field(default="", max_length=100)


class GitAction(BaseModel):
    action: Literal["stage", "unstage", "commit", "push", "pull", "fetch", "merge"]
    path: str = Field(default="", max_length=4096)
    message: str = Field(default="", max_length=4000)


class Note(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    path: str = Field(default="", max_length=4096)
    line: int | None = Field(default=None, ge=1)
    side: Literal["old", "new"] | None = None
    ref: str = Field(default="", max_length=300)


class Conversation(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    agent: Literal["auto", "claude", "codex", "kimi", "cursor", "opencode", "tapie"] = "auto"
    model: str = Field(default="", max_length=150, pattern=r"^[a-zA-Z0-9._:/@-]*$")


class GitHubAction(BaseModel):
    action: Literal["create", "merge"]
    name: str = Field(default="", max_length=256)
    base: str = Field(default="", max_length=256)
    body: str = Field(default="", max_length=12000)
    sha: str = Field(default="", max_length=64)
    pull: int | None = Field(default=None, ge=1)


BASE = "/workspaces/{workspace_id}/development"


class Remote(BaseModel):
    url: str = Field(min_length=1, max_length=2048)


@router.get(BASE + "/remote")
async def remote_status(request: Request, workspace_id: str) -> dict:
    workspace = await find_workspace(request.app, workspace_id)
    root = workspace.path
    url = (await git.git(root, "remote", "get-url", "origin", allowed=(0, 2, 128))).strip()
    if url.startswith("error:") or url.startswith("fatal:"):
        url = ""
    # Never expose embedded credentials from pre-existing remotes.
    if "@" in url and url.startswith("https://"):
        url = "설정된 주소에 인증 정보가 포함되어 표시할 수 없습니다."
    upstream = (await git.git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}", allowed=(0, 128))).strip()
    if upstream.startswith("fatal:"):
        upstream = ""
    ahead = behind = None
    if upstream:
        counts = (await git.git(root, "rev-list", "--left-right", "--count", "HEAD...@{upstream}")).split()
        ahead, behind = map(int, counts)
    return {"url": url, "upstream": upstream, "ahead": ahead, "behind": behind}


@router.post(BASE + "/remote")
async def add_remote(request: Request, workspace_id: str, body: Remote) -> dict:
    workspace = await find_workspace(request.app, workspace_id)
    url = git.github_url(body.url)
    async with worktrees.merge_lock_for(workspace.path):
        existing = (await git.git(workspace.path, "remote")).splitlines()
        if "origin" in existing:
            raise HTTPException(409, "origin이 이미 있습니다. 기존 원격은 변경하지 않았습니다.")
        await git.git(workspace.path, "remote", "add", "origin", url)
    return {"url": url}


@router.get(BASE)
async def development(request: Request, workspace_id: str) -> dict:
    workspace = await find_workspace(request.app, workspace_id)
    pool = request.app.state.pool
    settings, activity, tasks, processes = await asyncio.gather(
        read_settings(pool, workspace.id), recent_activity(pool, workspace.id),
        recent_tasks(pool, workspace.id), request.app.state.workspace_processes.statuses(workspace.id),
    )
    for item in activity:
        if item["kind"] == "command":
            item["data"].pop("log", None)
    return {"settings": settings, "activity": activity, "tasks": tasks, "processes": processes,
            "terminal_enabled": bool(os.environ.get("ANA_WORKSPACE_TERMINAL_TOKEN"))}


@router.patch(BASE)
async def save_settings(request: Request, workspace_id: str, body: Settings) -> dict:
    workspace = await find_workspace(request.app, workspace_id)
    patch = model_dict(body)
    if "commands" in patch:
        check_key(request.headers.get("x-ana-workspace-key", ""))
    if body.preview:
        target = urlsplit(body.preview)
        if target.scheme not in ("http", "https") or not target.hostname or target.username or target.password:
            raise HTTPException(422, "HTTP 또는 HTTPS 미리보기 주소를 입력하세요.")
    names = [command.name for command in body.commands]
    if len(set(names)) != len(names) or "terminal" in names:
        raise HTTPException(422, "명령 이름을 각각 다르게 입력하세요.")
    if any(command.port is not None and command.port not in PREVIEW_PORTS for command in body.commands):
        raise HTTPException(422, "미리보기 포트는 8300~8319 중에서 선택하세요.")
    return await update_settings(request.app.state.pool, workspace.id, patch)


@router.get(BASE + "/refs")
async def refs(request: Request, workspace_id: str) -> dict:
    workspace = await find_workspace(request.app, workspace_id)
    return await git.checkout_options(workspace.path)


@router.post(BASE + "/import")
async def import_workspace(request: Request, workspace_id: str, body: Checkout) -> dict:
    project = await find_workspace(request.app, workspace_id)
    if project.parent_id:
        project = await find_workspace(request.app, project.parent_id)
    pool = request.app.state.pool
    if body.mode != "pull":
        return (await git.import_checkout(pool, project, body.mode, body.source, body.name)).as_dict()

    if not body.source.isascii() or not body.source.isdecimal() or len(body.source) > 12 or int(body.source) < 1:
        raise HTTPException(422, "GitHub PR 번호를 입력하세요.")
    number = int(body.source)
    repo = await forge.repository(project.path)
    token = await token_for(request)
    pull = await forge.github("GET", f"/repos/{repo}/pulls/{number}", authenticated=authorized(request) or bool(token), token=token)
    branch_name = f"ana/pr/{number}"
    from packages.orchestrator.workspaces import list_branches
    for branch in await list_branches(pool, project.id):
        if branch.branch == branch_name:
            return branch.as_dict()
    ref = f"refs/ana/import/{uuid.uuid4().hex}"
    base_ref = f"{ref}-base"
    try:
        base = pull["base"]["ref"]
        await git.authenticated_git(project.path, "fetch", "--no-tags", "origin",
                                    f"refs/pull/{number}/head:{ref}", f"refs/heads/{base}:{base_ref}", token=token)
        sha = (await git.git(project.path, "rev-parse", ref)).strip()
        if sha != pull["head"]["sha"]:
            raise HTTPException(409, "가져오는 동안 PR이 갱신됐습니다. 다시 열어 주세요.")
        branch = await create_branch(
            pool, project_id=project.id, name=body.name or f"PR #{number} {pull['title']}",
            branch=branch_name, start_ref=sha, compare_ref=pull["base"]["sha"],
        )
        await update_settings(pool, branch.id, {"pull": number})
        return branch.as_dict()
    except BranchError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        with contextlib.suppress(HTTPException):
            await git.git(project.path, "update-ref", "-d", ref)
            await git.git(project.path, "update-ref", "-d", base_ref)


@router.get(BASE + "/changes")
async def changes(request: Request, workspace_id: str,
                  mode: Literal["working", "base"] = "working", ref: str = "") -> dict:
    return await git.changes(await find_workspace(request.app, workspace_id), mode, ref)


@router.get(BASE + "/diff")
async def diff(request: Request, workspace_id: str, path: str,
               mode: Literal["working", "staged", "base"] = "working", ref: str = "") -> dict:
    return await git.patch(await find_workspace(request.app, workspace_id), path, mode, ref)


@router.get(BASE + "/search")
async def search(request: Request, workspace_id: str, q: str = "") -> dict:
    workspace = await find_workspace(request.app, workspace_id)
    return {"paths": await git.search_files(workspace, q[:300])}


@router.post(BASE + "/git")
async def git_action(request: Request, workspace_id: str, body: GitAction) -> dict:
    workspace = await find_workspace(request.app, workspace_id)
    if body.action == "merge":
        if not workspace.parent_id or not workspace.branch:
            raise HTTPException(422, "병합할 작업 브랜치를 선택하세요.")
        if (await git.changes(workspace, "working"))["files"]:
            raise HTTPException(409, "브랜치의 변경 사항을 먼저 검토하고 커밋하세요.")
        try:
            merged = await merge_branch(request.app.state.pool, workspace.id)
        except BranchError as exc:
            raise HTTPException(409, str(exc)) from exc
        data = {"status": merged.status, "detail": merged.detail, "paths": list(merged.paths)}
        if merged.status == "merged":
            parent = await find_workspace(request.app, workspace.parent_id)
            with contextlib.suppress(HTTPException):
                data["commit"] = (await git.git(parent.path, "rev-parse", "HEAD")).strip()
    else:
        token = await token_for(request) if body.action in ("fetch", "pull", "push") else ""
        data = await git.git_action(workspace, body.action, body.path, body.message, token=token)
    await record_activity(request.app.state.pool, workspace.id, body.action, data)
    return data


@router.post(BASE + "/notes")
async def note(request: Request, workspace_id: str, body: Note) -> dict:
    workspace = await find_workspace(request.app, workspace_id)
    data = model_dict(body)
    if not body.text.strip():
        raise HTTPException(422, "검토 메모를 입력하세요.")
    if body.path:
        data["path"] = git.relative_path(body.path)
    return await record_activity(request.app.state.pool, workspace.id, "review", data)


@router.post(BASE + "/conversations")
async def new_chat(request: Request, workspace_id: str, body: Conversation) -> dict:
    owner = await find_workspace(request.app, workspace_id)
    if not body.name.strip():
        raise HTTPException(422, "대화 이름을 입력하세요.")
    if body.model and body.agent == "auto":
        raise HTTPException(422, "모델을 지정하려면 에이전트를 선택하세요.")
    row = await create_conversation(request.app.state.pool, owner, body.name.strip(), body.agent, body.model)
    return row.as_dict()


@router.get(BASE + "/tasks")
async def task_states(request: Request, workspace_id: str) -> dict:
    workspace = await find_workspace(request.app, workspace_id, owner=False)
    return {"tasks": await recent_tasks(request.app.state.pool, workspace.id)}


@router.get("/development/pending")
async def pending_requests(request: Request) -> dict:
    return {"requests": request.app.state.gate_registry.pending_requests()}


@router.get(BASE + "/github")
async def github_view(request: Request, workspace_id: str) -> dict:
    workspace = await find_workspace(request.app, workspace_id)
    repo = await forge.repository(workspace.path)
    settings = await read_settings(request.app.state.pool, workspace.id)
    return await forge.describe(repo, settings.get("issue"), settings.get("pull"),
                                authenticated=authorized(request))


@router.post(BASE + "/github")
async def github_action(request: Request, workspace_id: str, body: GitHubAction) -> dict:
    check_key(request.headers.get("x-ana-workspace-key", ""))
    workspace = await find_workspace(request.app, workspace_id)
    repo = await forge.repository(workspace.path)
    pool = request.app.state.pool
    if body.action == "create":
        branch = await worktrees.current_branch(workspace.path)
        if not branch or not body.name.strip() or not body.base.strip():
            raise HTTPException(422, "현재 브랜치와 PR 제목, 대상 브랜치가 필요합니다.")
        pull = await forge.github("POST", f"/repos/{repo}/pulls", payload={
            "title": body.name.strip(), "head": branch, "base": body.base.strip(), "body": body.body,
        })
        result = forge.item_info(pull)
        await update_settings(pool, workspace.id, {"pull": pull["number"]})
    else:
        settings = await read_settings(pool, workspace.id)
        pull = settings.get("pull")
        if not pull or body.pull != pull or not body.sha:
            raise HTTPException(422, "병합할 PR을 열어 확인하세요.")
        remote = await forge.github("PUT", f"/repos/{repo}/pulls/{pull}/merge", payload={"sha": body.sha})
        result = {"number": pull, "status": "merged" if remote.get("merged") else "failed",
                  "commit": remote.get("sha"), "detail": remote.get("message")}
    await record_activity(pool, workspace.id, f"pr_{body.action}", result)
    return result


class ProcessAction(BaseModel):
    name: str
    action: Literal["start", "stop", "logs"]


@router.post(BASE + "/process")
async def process_action(request: Request, workspace_id: str, body: ProcessAction) -> dict:
    check_key(request.headers.get("x-ana-workspace-key", ""))
    workspace = await find_workspace(request.app, workspace_id)
    processes = request.app.state.workspace_processes
    if body.action == "start":
        options = await read_settings(request.app.state.pool, workspace.id)
        command = next((item for item in options.get("commands", []) if item["name"] == body.name), None)
        if command is None:
            raise HTTPException(404, "등록된 명령을 찾지 못했습니다.")
        entry = await processes.start(workspace, body.name, command["command"], command.get("port"))
        return entry.snapshot()
    entry = processes.items.get((workspace.id, body.name))
    if entry is None:
        if body.action == "logs":
            history = await recent_activity(request.app.state.pool, workspace.id)
            prior = next((event["data"] for event in history if event["kind"] == "command"
                          and event["data"].get("name") == body.name), None)
            if prior is not None:
                return {"running": False, **prior}
        raise HTTPException(404, "실행 기록이 없습니다.")
    if body.action == "stop":
        await entry.stop()
    return entry.snapshot()


@router.websocket("/ws/workspace-terminal")
async def terminal(socket: WebSocket) -> None:
    from apps.server.app.websocket import allowed_origins

    origin = socket.headers.get("origin")
    if origin and origin not in allowed_origins():
        await socket.close(code=1008)
        return
    await socket.accept()
    try:
        auth = await asyncio.wait_for(socket.receive_json(), timeout=5)
        if not isinstance(auth, dict):
            raise HTTPException(403, "터미널 인증에 실패했습니다.")
        check_key(str(auth.get("key", "")))
        workspace = await find_workspace(socket.app, socket.query_params.get("workspace", ""))
        entry = await socket.app.state.workspace_processes.start(workspace, "terminal")
    except WebSocketDisconnect:
        return
    except (HTTPException, TimeoutError, ValueError, OSError) as exc:
        detail = exc.detail if isinstance(exc, HTTPException) else "터미널을 열지 못했습니다."
        await socket.close(code=1008, reason=str(detail)[:38])
        return

    updates: asyncio.Queue = asyncio.Queue(maxsize=256)
    initial = bytes(entry.buffer)
    entry.updates.add(updates)

    async def output() -> None:
        await socket.send_bytes(initial)
        while (data := await updates.get()) is not None:
            await socket.send_bytes(data)

    async def receive() -> None:
        while True:
            data = await socket.receive_json()
            if not isinstance(data, dict):
                continue
            if data.get("type") == "input" and isinstance(data.get("text"), str):
                entry.input(data["text"])
            elif data.get("type") == "resize":
                rows, cols = data.get("rows"), data.get("cols")
                if isinstance(rows, int) and isinstance(cols, int) and 1 <= rows <= 300 and 1 <= cols <= 600:
                    entry.resize(rows, cols)
            elif data.get("type") == "stop":
                await entry.stop()
                return

    handlers = [asyncio.create_task(output()), asyncio.create_task(receive())]
    try:
        await asyncio.wait(handlers, return_when=asyncio.FIRST_COMPLETED)
    finally:
        entry.updates.discard(updates)
        for handler in handlers:
            handler.cancel()
        await asyncio.gather(*handlers, return_exceptions=True)
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await socket.close()
