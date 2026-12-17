import asyncio
import contextlib
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime

from dotenv import load_dotenv

# Must run before any route/module reads env vars (e.g. build_adapter()'s
# EnvBuilder / ANA_ALLOWED_ORIGINS): without this, a developer's local .env
# (per the plan's dev-verification instructions: `cp .env.example .env` then
# run uvicorn directly, not via docker-compose) is silently ignored — only
# docker-compose's `env_file:` path actually works. No-op if no .env file is
# present (e.g. inside Docker), and does not override already-set env vars.
load_dotenv()

from typing import Optional

from fastapi import FastAPI, HTTPException, Query, Request, Response
from pydantic import BaseModel
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from apps.server.app.capabilities import router as capabilities_router
from apps.server.app.workspace_development import router as workspace_development_router
from apps.server.app.workspace_processes import WorkspaceProcesses
from apps.server.app.workspace_files import router as workspace_files_router
from apps.server.app import scheduler
from apps.server.app.runners import RunnerRegistry
from apps.server.app.gate import router as gate_router
from apps.server.app.workspace_import import router as workspace_import_router
from apps.server.app.graph import build_graph
from apps.server.app.usage_sync import sync_usage
from apps.server.app.websocket import allowed_origins, build_adapter, router as chat_router
from packages.governance import audit
from packages.governance.audit import run_audit_migrations
from packages.governance.secrets import SecretCipher, run_secret_migrations
from packages.governance.session import GateRegistry
from packages.memory.db import create_pool, run_migrations
from packages.memory.embeddings import EmbeddingModel
from packages.memory.conversation import load_conversation_context
from packages.memory.rag import (
    list_threads,
    thread_history,
    thread_totals,
    thread_turn,
)
from packages.governance.workspace import session_workspace, workspace_root
from packages.observability.claude_usage import fetch_rate_limits as fetch_claude_limits
from packages.observability.codex_usage import read_rate_limits as read_codex_rate_limits
from packages.observability.cursor_usage import fetch_rate_limits as fetch_cursor_limits
from packages.observability.kimi_usage import fetch_rate_limits as fetch_kimi_limits
from packages.observability.ai_route_usage import fetch_rate_limits as fetch_ai_route_limits
from packages.observability.limits import UsageTracker
from packages.orchestrator.containers import containers_enabled, parse_ports, stop_workspace
from packages.orchestrator.handoff import AGENTS
from packages.observability.limits import windows_for
from packages.orchestrator.models import model_catalog
from packages.orchestrator.routing import EFFORTS, load_routing_table
from packages.orchestrator.schedules import (
    CronError,
    create_schedule,
    delete_schedule,
    describe,
    get_schedule,
    list_schedules,
    run_schedules_migrations,
    update_schedule,
)
from packages.orchestrator.settings import (
    AUTH_MODES,
    GOVERNANCE_MODES,
    enabled_agents,
    read_auth_mode,
    read_disabled_agents,
    write_disabled_agents,
    read_governance_mode,
    write_governance_mode,
    read_routing_structured,
    write_routing_structured,
    read_routing,
    read_system_prompt,
    write_auth_mode,
    write_routing,
    write_system_prompt,
)
from packages.orchestrator.branch_names import conventional_problem, suggest_branch_name
from packages.orchestrator.branches import BranchError
from packages.orchestrator.branch_store import (
    NoSuchBranch,
    branch_capability,
    create_branch,
    delete_branch,
    delete_project_branches,
    merge_branch,
)
from packages.orchestrator.workspaces import (
    SELF_WORKSPACE_ID,
    WorkspacePathError,
    create_workspace,
    ensure_self_workspace,
    get_workspace,
    set_container_settings,
    set_workspace_archived,
    set_workspace_icon,
    set_workspace_system_prompt,
    forget_workspace,
    list_workspaces,
    rename_workspace,
    run_workspace_migrations,
    self_workspace_path,
)
from packages.observability.metrics import active_sessions, render
from packages.observability.tracing import Tracer
from packages.remote.discord_bridge import DiscordBridge, DiscordConfig
from packages.remote.discord_client import DiscordAPI, DiscordGateway


def start_discord_bridge(gate_registry):
    """Wires the Discord bridge onto the gate, or returns None.

    Returning None rather than raising is the point: a missing token means the
    feature is off, and a bridge that fails to start must not stop ANA from
    serving the browser that can already answer everything."""
    config = DiscordConfig.from_env()
    if config is None:
        return None
    try:
        api = DiscordAPI(config.token)
        bridge = DiscordBridge(config=config, api=api, registry=gate_registry)
        gateway = DiscordGateway(config.token, bridge.handle_interaction)
        gate_registry.notifier = bridge
        return api, gateway, asyncio.create_task(gateway.run(), name="discord-gateway")
    except Exception:  # noqa: BLE001 - never load-bearing
        logging.getLogger(__name__).warning("discord bridge failed to start", exc_info=True)
        return None


async def stop_discord_bridge(started) -> None:
    api, gateway, task = started
    gateway.stop()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task
    with contextlib.suppress(Exception):
        await api.close()


# ANA's own loggers had no handler: uvicorn configures its own and nothing
# else, so everything below WARNING was dropped and the rest reached stderr
# only through logging's last-resort handler. A turn that failed to be
# written down said so into a void.
logging.basicConfig(
    level=os.environ.get("ANA_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    dsn = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/ana")

    pool = await create_pool(dsn)
    await run_migrations(pool)
    await run_audit_migrations(pool)
    await run_secret_migrations(pool)
    await run_workspace_migrations(pool)
    async with pool.connection() as conn:
        await conn.execute(
            """UPDATE workspace_task_state
               SET state = state || '{"status":"error","error":"서버가 재시작되어 작업이 중단되었습니다."}'::jsonb
               WHERE state->>'status' IN ('running', 'queued')"""
        )
    await run_schedules_migrations(pool)
    # ANA's own repository as a workspace, when it is mounted: the agent that
    # edits this file is reachable from the same list, and under the same gate,
    # as every other project. A no-op when ANA_SELF_WORKSPACE is unset.
    with contextlib.suppress(Exception):
        await ensure_self_workspace(pool)

    async with AsyncPostgresSaver.from_conn_string(dsn) as checkpointer:
        await checkpointer.setup()

        app.state.pool = pool
        app.state.workspace_processes = WorkspaceProcesses(pool)
        app.state.embedding_model = EmbeddingModel()
        # Warmed here rather than on the first turn. The first embedding
        # loads the ONNX model and builds its session, which on a small
        # machine takes longer than anyone waits — and it happens inside the
        # finally that writes the turn down, so the turn is answered and then
        # appears to vanish. Paying it at startup also means a model that
        # cannot be loaded says so here instead of eating a conversation.
        try:
            await asyncio.to_thread(app.state.embedding_model.embed_one, "warm")
        except Exception:  # noqa: BLE001 - ANA still answers without memory
            logging.getLogger(__name__).exception("the embedding model failed to load")
        app.state.checkpointer = checkpointer
        app.state.graph = build_graph(checkpointer)
        app.state.secret_cipher = SecretCipher()
        # No Langfuse configuration means a no-op tracer, not a failure.
        app.state.tracer = Tracer.from_env()
        app.state.usage_tracker = UsageTracker()
        # One runner per conversation, outliving the browser tabs that watch it:
        # a turn takes minutes and must not die because someone opened another
        # workspace (apps/server/app/runners.py).
        app.state.runners = RunnerRegistry()
        app.state.gate_registry = GateRegistry(
            approval_timeout=float(os.environ.get("ANA_APPROVAL_TIMEOUT_SECONDS", 300)),
            # Longer than an approval on purpose: an approval interrupts someone
            # who is watching the agent work, a question can arrive when they
            # have walked away. A timeout here is a result, not a failure — the
            # agent is told to state its assumption and carry on.
            question_timeout=float(os.environ.get("ANA_QUESTION_TIMEOUT_SECONDS", 900)),
        )
        # A second door to the same pending requests, for answering from a
        # phone (packages/remote). Unset ANA_DISCORD_BOT_TOKEN and none of this
        # exists: the notifier stays null and the gate behaves as before.
        discord = start_discord_bridge(app.state.gate_registry)
        # Turns that start without anybody typing
        # (packages/orchestrator/schedules.py).
        scheduler_task = scheduler.start(app)

        yield

        await scheduler.stop(scheduler_task)
        if discord is not None:
            await stop_discord_bridge(discord)
        # Every runner, with its CLI subprocesses and gate tokens, belongs to
        # this process: shutting down without closing them leaves orphans.
        await app.state.runners.close_all()
        await app.state.workspace_processes.close()

    await pool.close()


app = FastAPI(title="ANA Core Loop", lifespan=lifespan)
app.include_router(chat_router)
app.include_router(gate_router)
app.include_router(workspace_import_router)
app.include_router(capabilities_router)
app.include_router(workspace_files_router)
app.include_router(workspace_development_router)


@app.middleware("http")
async def cors_for_allowed_origins(request: Request, call_next):
    """Hand-rolled instead of CORSMiddleware so the allowed set is read per
    request from the same allowed_origins() the WebSocket handshake check
    uses — CORSMiddleware freezes its origin list at construction time,
    which would silently diverge from the WS check whenever
    ANA_ALLOWED_ORIGINS changes.

    The browser needs this because the UI (port 3005) and the API (8100) are
    different origins, so GET /threads/{id}/turns is a cross-origin request."""
    origin = request.headers.get("origin")
    permitted = origin is not None and origin in allowed_origins()

    if request.method == "OPTIONS" and request.headers.get(
        "access-control-request-method"
    ):
        response = Response(status_code=204 if permitted else 403)
    else:
        response = await call_next(request)

    if permitted:
        response.headers["Access-Control-Allow-Origin"] = origin
        # The UI creates and edits workspaces, secrets and settings, so the
        # preflight has to allow the methods it actually uses — a GET-only
        # list fails the PATCH with "Method PATCH is not allowed".
        response.headers["Access-Control-Allow-Methods"] = (
            "GET, POST, PATCH, PUT, DELETE, OPTIONS"
        )
        response.headers["Access-Control-Allow-Headers"] = "content-type,x-ana-workspace-key"
        response.headers["Vary"] = "Origin"
    return response


@app.get("/metrics")
async def metrics() -> Response:
    """Prometheus exposition. Unauthenticated like the rest of the API, and
    bound to the internal network by the same deployment assumption."""
    body, content_type = render()
    return Response(content=body, media_type=content_type)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


class WorkspaceCreate(BaseModel):
    name: str = ""
    branch: str = ""
    reuse_existing: bool = False
    # Optional: an existing project directory to adopt. Left out, ANA makes one
    # under ANA_WORKSPACE_ROOT named after the workspace.
    path: str | None = None
    clone_url: str | None = None


class WorkspaceRename(BaseModel):
    name: str | None = None
    # Container settings. Absent fields are left as they are, so a rename does
    # not silently reset them.
    container_enabled: bool | None = None
    container_image: str | None = None
    container_ports: list | None = None
    system_prompt: str | None = None
    # Archiving only moves the workspace out of the main list; the row, the
    # folder and the conversation all stay.
    archived: bool | None = None
    # An emoji, or a small image as a data URL. "" removes it.
    icon: str | None = None


@app.get("/workspaces")
async def workspaces(request: Request, limit: int = Query(default=500, ge=1, le=1000)) -> dict:
    """The folders ANA works in, each with its lead agent's conversation
    activity. A workspace owns exactly one conversation, so its id is also the
    thread id."""
    return {"workspaces": await list_workspaces(request.app.state.pool, limit=limit)}


@app.get("/workspaces/{workspace_id}/agents")
async def workspace_agents(request: Request, workspace_id: str) -> dict:
    """A branch's saved workers, without sending transcripts and tool inputs."""
    if await get_workspace(request.app.state.pool, workspace_id) is None:
        raise HTTPException(status_code=404, detail="workspace not found")
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute(
            """SELECT id, created_at, meta->'subagents' FROM turns
               WHERE thread_id = %s AND meta ? 'subagents'
               ORDER BY id DESC""",
            (workspace_id,),
        )
        rows = await cur.fetchall()
    agents = [
        {"turn_id": turn_id, "created_at": created_at.isoformat(), "id": task.get("id"),
         "title": task.get("title"), "agent": task.get("agent"),
         "status": task.get("status")}
        for turn_id, created_at, tasks in rows for task in (tasks or [])
        if isinstance(task, dict) and task.get("id")
    ]
    return {"agents": agents}


@app.post("/workspaces")
async def add_workspace(request: Request, body: WorkspaceCreate) -> dict:
    if body.clone_url:
        from apps.server.app.workspace_import import import_repository
        return await import_repository(
            request, url=body.clone_url, name=body.name, path=body.path,
            branch=body.branch, reuse_existing=body.reuse_existing,
        )
    if not body.name.strip():
        raise HTTPException(status_code=422, detail="workspace name is required")
    try:
        workspace = await create_workspace(
            request.app.state.pool, name=body.name, path=body.path
        )
    except WorkspacePathError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return workspace.as_dict()


@app.patch("/workspaces/{workspace_id}")
async def patch_workspace(request: Request, workspace_id: str, body: WorkspaceRename) -> dict:
    pool = request.app.state.pool
    touched = False

    if body.name is not None:
        if not body.name.strip():
            raise HTTPException(status_code=422, detail="workspace name is required")
        touched = await rename_workspace(pool, workspace_id, body.name) or touched

    if body.system_prompt is not None:
        touched = await set_workspace_system_prompt(
            pool, workspace_id, body.system_prompt
        ) or touched

    if body.archived is not None:
        touched = await set_workspace_archived(pool, workspace_id, body.archived) or touched

    if body.icon is not None:
        try:
            touched = await set_workspace_icon(pool, workspace_id, body.icon) or touched
        except ValueError as exc:
            # What is wrong with the icon is something the user can fix, so it
            # is said in the response rather than logged as a server fault.
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    if (
        body.container_enabled is not None
        or body.container_image is not None
        or body.container_ports is not None
    ):
        current = await get_workspace(pool, workspace_id)
        if current is None:
            raise HTTPException(status_code=404, detail="no such workspace")
        touched = await set_container_settings(
            pool,
            workspace_id,
            enabled=(
                current.container_enabled
                if body.container_enabled is None
                else body.container_enabled
            ),
            image=(
                current.container_image if body.container_image is None else body.container_image
            ),
            # Normalized on the way in: values come from the UI and end up as
            # `docker run -p` arguments.
            ports=[
                p.as_dict()
                for p in parse_ports(
                    list(current.container_ports)
                    if body.container_ports is None
                    else body.container_ports
                )
            ],
        ) or touched

    if not touched:
        raise HTTPException(status_code=404, detail="no such workspace")
    updated = await get_workspace(pool, workspace_id)
    return {"status": "ok", **(updated.as_dict() if updated else {"id": workspace_id})}


class BranchCreate(BaseModel):
    name: str
    # The git branch ("feat/abc"). Left out, a conventional `<type>/<topic>`
    # name is derived from the name when that can be done faithfully;
    # otherwise the request is refused and asks for one.
    branch: str | None = None
    start_ref: str = ""
    # An emoji or a small image as a data URL, as for a workspace.
    icon: str | None = None


class BranchMerge(BaseModel):
    # Main's lead agent edits the project folder directly and ANA never
    # commits for it, so a project with uncommitted changes is the normal
    # case. The merge refuses it; this is the user saying "commit it first".
    commit_project: bool = False


@app.post("/workspaces/{project_id}/branches")
async def add_branch(request: Request, project_id: str, body: BranchCreate) -> dict:
    """A feature branch of this project: its own checkout, its own lead agent,
    its own conversation."""
    if (body.branch or "").strip():
        problem = conventional_problem(body.branch.strip())
        if problem:
            raise HTTPException(status_code=422, detail=problem)
    try:
        branch = await create_branch(
            request.app.state.pool,
            project_id=project_id,
            name=body.name,
            branch=body.branch,
            icon=body.icon or "", start_ref=body.start_ref,
        )
    except BranchError as exc:
        # Every one of these is something the user can act on — not a git
        # repository, a name already taken, a project that is itself a branch.
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return branch.as_dict()


@app.get("/branch-name-suggestion")
async def branch_name_suggestion(name: str = "") -> dict:
    """An offline, editable suggestion for the git branch field. `branch` is
    null when the name cannot be rendered faithfully, and the form then asks
    the user to type one."""
    return {"branch": suggest_branch_name(name[:200])}


@app.get("/workspaces/{workspace_id}/branch-capability")
async def branch_capability_endpoint(request: Request, workspace_id: str) -> dict:
    """Whether this workspace can host branches, and the reason when it
    cannot — so the UI disables the button *and* says why."""
    can, reason = await branch_capability(request.app.state.pool, workspace_id)
    return {"can_branch": can, "reason": reason}


@app.post("/workspaces/{branch_id}/merge")
async def merge_branch_endpoint(
    request: Request, branch_id: str, body: BranchMerge | None = None
) -> dict:
    """Merges the branch into its project.

    A conflict is never resolved here. It is aborted in the project, left as
    markers in the branch's own checkout, and handed to that branch's lead
    agent as a turn: it has the context of the work that conflicts, and its
    checkout is the only place the gate lets it work."""
    pool = request.app.state.pool
    try:
        outcome = await merge_branch(
            pool, branch_id, commit_project=(body or BranchMerge()).commit_project
        )
    except NoSuchBranch as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BranchError as exc:
        # The workspace exists, it is just not a branch — something the caller
        # can fix, which is not what a 404 says.
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    detail = outcome.detail
    # Only an actual conflict is handed over. `unresolved` means the agent is
    # already on it, and `failed` has no markers for anyone to resolve — a
    # turn for either would send it looking for work that is not there.
    if outcome.status == "conflict":
        detail = await _hand_conflict_to_branch(request.app, branch_id, outcome)
    return {"status": outcome.status, "detail": detail, "paths": list(outcome.paths)}


async def _hand_conflict_to_branch(app_, branch_id: str, outcome) -> str:
    """Submits the conflict to the branch's own conversation.

    Imported here rather than at module import, as the scheduler does and for
    the same reason: websocket.py pulls in the adapters and the MCP wiring."""
    from apps.server.app.websocket import ensure_runner

    listed = "\n".join(f"- {path}" for path in outcome.paths) or "- (git 출력 참고)"
    prompt = (
        "main으로 머지하려다 충돌이 났다. 프로젝트 쪽 머지는 되돌렸고, 네 "
        "체크아웃에 main을 머지해 두었으니 충돌 표시(<<<<<<<)는 네 작업 폴더의 "
        f"이 파일들에 있다:\n{listed}\n\n"
        "충돌을 해결하고 커밋해라. 끝나면 사용자가 머지를 다시 누른다.\n\n"
        f"git이 남긴 출력:\n{outcome.detail}"
    )
    try:
        runner = await ensure_runner(app_, branch_id)
        if runner.busy:
            return (
                "충돌 났다. 이 브랜치 대화가 지금 다른 작업 중이라 넘기지 못했다 — "
                "그 턴이 끝나면 다시 눌러라."
            )
        await runner.submit(prompt, "auto", True)
    except Exception as exc:  # noqa: BLE001 - the conflict still has to be reported
        logger.warning("could not hand the conflict to %s", branch_id, exc_info=True)
        return f"충돌 났다. 브랜치 에이전트에게 넘기지 못했다: {exc}"
    return "충돌 났다. 이 브랜치의 에이전트에게 해결을 맡겼다."


@app.get("/workspaces/capabilities")
async def workspace_capabilities() -> dict:
    """What this deployment can do with workspaces.

    `containers`: whether per-workspace containers can run here at all — the UI
    disables the switch rather than letting a user turn on something that would
    only fail at the first turn. `self_workspace`: the id of the workspace that
    points at ANA's own source tree, or null when the repository is not
    mounted; the UI marks that row, since work done there changes ANA."""
    return {
        "containers": containers_enabled(),
        "self_workspace": SELF_WORKSPACE_ID if self_workspace_path() else None,
    }


@app.delete("/workspaces/{workspace_id}")
async def delete_workspace(
    request: Request, workspace_id: str, purge: bool = True, force: bool = False
) -> dict:
    """Deletes the workspace and, unless `purge=false`, its conversation —
    turns and checkpoints — so reopening the same id starts empty. The folder
    and the audit log stay: the user owns the files, and the audit log outlives
    the conversation that caused it.

    A branch is deleted as a branch: its checkout and its git branch go too,
    and the delete is refused while it holds commits the project does not have
    — that branch is the only copy of that work — unless `force`. Deleting a
    *project* takes its branches with it; leaving them would orphan
    conversations with no project to list them under."""
    pool = request.app.state.pool
    existing = await get_workspace(pool, workspace_id)
    if existing is not None and existing.parent_id is not None:
        try:
            await delete_branch(pool, workspace_id, force=force, purge=purge)
        except BranchError as exc:
            # 409, not 422: the request is fine, the branch's state is what
            # says no, and the user can retry it with force.
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    else:
        if existing is not None:
            await delete_project_branches(pool, workspace_id)
        if not await forget_workspace(pool, workspace_id, purge=purge):
            raise HTTPException(status_code=404, detail="no such workspace")
    processes = getattr(request.app.state, "workspace_processes", None)
    if processes is not None:
        await processes.stop_workspace(workspace_id)
    runners = getattr(request.app.state, "runners", None)
    if runners is not None:
        await runners.drop(workspace_id)
    # The container is named after the workspace, so one left running would
    # outlive the thing that asked for it — holding its published ports, and
    # waiting to be inherited by whatever next takes this id.
    with contextlib.suppress(Exception):
        await stop_workspace(workspace_id)
    return {"status": "forgotten", "id": workspace_id}


class SettingsUpdate(BaseModel):
    routing: str | None = None
    system_prompt: str | None = None
    # CLIs to switch off. The router skips them, failover skips them, and the
    # composer stops offering them; at least one has to stay on.
    disabled_agents: list[str] | None = None
    # "pro" (subscription) or "api" (key + base URL) — the two modes
    # ~/.bashrc defines. Changing it used to mean editing .env and restarting.
    auth_mode: str | None = None
    # "normal" or "yolo": whether approvals still reach a human.
    governance_mode: str | None = None


class RoutingRung(BaseModel):
    agent: str
    model: str = ""
    effort: str = ""
    tier: str = ""
    # The window this rung watches and the utilization at which it is spent.
    # Both empty means the last rung, where everything lands.
    window: str = ""
    utilization: float | None = None


class RoutingUpdate(BaseModel):
    lead: list[RoutingRung]
    workers: dict[str, list[RoutingRung]] = {}
    tiers: list[str] | None = None


class ScheduleCreate(BaseModel):
    workspace_id: str
    name: str
    cron: str
    prompt: str
    enabled: bool = True


class ScheduleUpdate(BaseModel):
    name: str | None = None
    cron: str | None = None
    prompt: str | None = None
    enabled: bool | None = None


def _schedule_json(schedule) -> dict:
    return {
        "id": schedule.id,
        "workspace_id": schedule.workspace_id,
        "name": schedule.name,
        "cron": schedule.cron,
        # What the expression says, in words: this list should not require
        # knowing cron to read.
        "cron_text": describe(schedule.cron),
        "prompt": schedule.prompt,
        "enabled": schedule.enabled,
        "created_by": schedule.created_by,
        "created_at": schedule.created_at.isoformat(),
        "next_run_at": schedule.next_run_at.isoformat() if schedule.next_run_at else None,
        "last_run_at": schedule.last_run_at.isoformat() if schedule.last_run_at else None,
        "last_status": schedule.last_status,
        "last_detail": schedule.last_detail,
    }


@app.get("/schedules")
async def get_schedules(request: Request, workspace_id: str | None = None) -> dict:
    rows = await list_schedules(request.app.state.pool, workspace_id=workspace_id)
    return {"schedules": [_schedule_json(row) for row in rows]}


@app.post("/schedules")
async def post_schedule(request: Request, body: ScheduleCreate) -> dict:
    try:
        created = await create_schedule(
            request.app.state.pool,
            workspace_id=body.workspace_id,
            name=body.name,
            cron=body.cron,
            prompt=body.prompt,
            enabled=body.enabled,
            created_by="user",
        )
    except CronError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _schedule_json(created)


@app.patch("/schedules/{schedule_id}")
async def patch_schedule(request: Request, schedule_id: str, body: ScheduleUpdate) -> dict:
    try:
        updated = await update_schedule(
            request.app.state.pool,
            schedule_id,
            name=body.name,
            cron=body.cron,
            prompt=body.prompt,
            enabled=body.enabled,
        )
    except CronError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="no such schedule")
    return _schedule_json(updated)


@app.delete("/schedules/{schedule_id}")
async def remove_schedule(request: Request, schedule_id: str) -> dict:
    if not await delete_schedule(request.app.state.pool, schedule_id):
        raise HTTPException(status_code=404, detail="no such schedule")
    return {"status": "deleted", "id": schedule_id}


@app.post("/schedules/{schedule_id}/run")
async def run_schedule_now(request: Request, schedule_id: str) -> dict:
    """Runs it this second, without touching when it runs next. The point is
    to see what a job actually does before trusting it to a clock."""
    schedule = await get_schedule(request.app.state.pool, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="no such schedule")
    from apps.server.app.websocket import ensure_runner

    runner = await ensure_runner(request.app, schedule.workspace_id)
    if runner.busy:
        raise HTTPException(status_code=409, detail="그 대화는 지금 다른 턴을 돌리고 있다")
    await runner.submit(schedule.prompt, "auto", True)
    return {"status": "started", "id": schedule_id}


async def _ai_route_key(request: Request) -> str:
    """The AI Route key from the environment, else from the stored secrets."""
    from packages.governance.secrets import load_secrets

    key = os.environ.get("AI_ROUTE_API_KEY", "")
    if not key:
        with contextlib.suppress(Exception):
            secrets = await load_secrets(request.app.state.pool, request.app.state.secret_cipher)
            key = next((item.value for item in secrets if item.name == "AI_ROUTE_API_KEY"), "")
    return key


@app.get("/routing")
async def routing_rules(request: Request) -> dict:
    """The ladder as data, plus what a rung may say.

    The editor used to be a YAML text box, which asked the person changing one
    threshold to know the file format. The vocabulary travels with the rules so
    the form can offer exactly what the router accepts."""
    rules = read_routing_structured()
    # Whatever the rules already name, so a model this build has not heard of
    # keeps its place in the picker instead of vanishing on first edit.
    used: dict[str, list[str]] = {}
    for rungs in [rules["lead"], *rules["workers"].values()]:
        for rung in rungs:
            if rung.get("model"):
                used.setdefault(rung["agent"], []).append(rung["model"])
    ai_route_key = await _ai_route_key(request)
    models = await asyncio.to_thread(model_catalog, used, ai_route_key=ai_route_key)
    # A saved TAPIE/AI Route model can outlive the account's plan. Show the
    # effective choice so the editor does not offer an unusable auto model.
    for rungs in [rules["lead"], *rules["workers"].values()]:
        for rung in rungs:
            if rung["agent"] == "tapie" and rung["model"] not in models["tapie"]:
                rung["model"] = models["tapie"][0]
    return {
        **rules,
        "agents": list(AGENTS),
        "efforts": {agent: list(levels) for agent, levels in EFFORTS.items()},
        "models": models,
        # Every window name a rung may use, and which agent actually has
        # which: a rung pointing at a window its CLI does not have would never
        # be left, so the editor offers only the real ones.
        "windows": [
            {"key": "five_hour", "label": "5시간"},
            {"key": "seven_day", "label": "7일"},
            {"key": "monthly", "label": "이번 달"},
        ],
        "windows_by_agent": {
            agent: [spec.key for spec in windows_for(agent)]
            for agent in AGENTS
        },
        # A rung naming a switched-off CLI is kept rather than dropped — the
        # rules outlive the switch — so the editor needs to know which ones
        # the router is currently skipping.
        "disabled_agents": list(read_disabled_agents()),
    }


@app.put("/routing")
async def update_routing_rules(body: RoutingUpdate) -> dict:
    try:
        write_routing_structured(body.model_dump())
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return read_routing_structured()


@app.get("/models")
async def models() -> dict:
    """The (CLI, model) pairs the ladder knows, in ladder order. The composer
    offers exactly these, so a manual pick is always something the router could
    have chosen on its own."""
    ladder = load_routing_table()
    # Only the CLIs that are switched on: the composer's manual picks are
    # supposed to be choices the router could have made itself, and a rung
    # naming a disabled CLI is no longer one of them.
    allowed = set(enabled_agents())
    return {
        "auto": True,
        "agents": [agent for agent in AGENTS if agent in allowed],
        "tiers": list(ladder.tiers),
        "worker_tiers": [
            {"agent": r.agent, "model": r.model, "effort": r.effort, "tier": r.tier}
            for r in ladder.lead if r.tier and r.agent in allowed
        ],
        "lead": [
            {"agent": r.agent, "model": r.model, "label": r.label, "effort": r.effort, "tier": r.tier}
            for r in ladder.lead
            if r.agent in allowed
        ],
    }


@app.get("/settings")
async def get_settings() -> dict:
    """The editable configuration: the routing rules the router actually loads,
    the system prompt appended to every agent, and which billing mode the
    Claude CLI runs under."""
    return {
        "routing": read_routing(),
        "system_prompt": read_system_prompt(),
        "auth_mode": read_auth_mode(),
        "auth_modes": list(AUTH_MODES),
        "governance_mode": read_governance_mode(),
        "governance_modes": list(GOVERNANCE_MODES),
        # Which CLIs ANA may use, and which of them the user switched off. The
        # full list travels with the answer so the page can offer a CLI this
        # build knows about without hard-coding the names a second time.
        "agents": list(AGENTS),
        "disabled_agents": list(read_disabled_agents()),
    }


@app.put("/settings")
async def put_settings(body: SettingsUpdate) -> dict:
    if body.routing is not None:
        try:
            write_routing(body.routing)
        except Exception as exc:  # noqa: BLE001 - the editor is exactly where a
            # typo happens, so the error text is the useful part.
            raise HTTPException(status_code=422, detail=f"routing rules: {exc}") from exc
    if body.system_prompt is not None:
        write_system_prompt(body.system_prompt)
    if body.auth_mode is not None:
        try:
            write_auth_mode(body.auth_mode)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if body.governance_mode is not None:
        try:
            write_governance_mode(body.governance_mode)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if body.disabled_agents is not None:
        try:
            write_disabled_agents(body.disabled_agents)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    # Takes effect on the next WebSocket connection: the adapters for an open
    # conversation were built with the mode that was current when it started.
    return {
        "status": "ok",
        "routing": read_routing(),
        "system_prompt": read_system_prompt(),
        "auth_mode": read_auth_mode(),
        # Unlike the others this one takes effect on the very next tool call:
        # the gate reads it per call, not per connection.
        "governance_mode": read_governance_mode(),
        "governance_modes": list(GOVERNANCE_MODES),
        "agents": list(AGENTS),
        # Like the routing rules: read back rather than echoed, so the page
        # shows what was stored (ordered, filtered) and not what was sent.
        "disabled_agents": list(read_disabled_agents()),
    }


# How long a provider's own usage figure is reused before it is read again.
# The status bar polls every 20 seconds per open tab, and each read is an HTTP
# round trip to someone else's API (or an OAuth refresh): without this, three
# tabs meant nine provider calls a minute for numbers that move in percent.
USAGE_READ_TTL_SECONDS = float(os.environ.get("ANA_USAGE_READ_TTL_SECONDS", 60))
_usage_reads: dict[str, tuple[float, dict]] = {}


async def _reported_windows(agent: str, read) -> dict:
    """One provider's reported windows, cached and read off the event loop.

    The readers are blocking HTTP/disk calls. Awaited inline they stalled
    every other request on the server — including a turn's frames — for as
    long as the provider took to answer."""
    cached = _usage_reads.get(agent)
    now = time.monotonic()
    if cached and now - cached[0] < USAGE_READ_TTL_SECONDS:
        return cached[1]
    try:
        windows = await asyncio.to_thread(read)
    except Exception:  # noqa: BLE001 - a provider that cannot be asked is not an error
        windows = None
    # The attempt is cached either way: a provider that is down should not be
    # retried on every poll.
    _usage_reads[agent] = (now, windows or {})
    return windows or {}


@app.get("/usage")
async def usage(request: Request) -> dict:
    """Per-agent usage windows for the status bar.

    Re-reads cheap disk/HTTP sources so a restarted server has real figures
    before it has run a turn. Claude/Cursor/Kimi hit the same quota APIs their
    CLIs' `/usage` commands use; Codex still comes from its rollout log.
    OpenCode has no such API at all and therefore no window to report.

    A CLI the settings page has switched off is left out entirely — including
    its quota call, which is a network round trip for a CLI that will not be
    answering anything."""
    tracker = request.app.state.usage_tracker
    allowed = set(enabled_agents())
    sources = {
        "codex": read_codex_rate_limits,
        "claude": fetch_claude_limits,
        "cursor": fetch_cursor_limits,
        "kimi": fetch_kimi_limits,
    }
    if "tapie" in allowed:
        key = await _ai_route_key(request)
        if key:
            sources["tapie"] = lambda: fetch_ai_route_limits(key)
    wanted = [(agent, read) for agent, read in sources.items() if agent in allowed]
    # Together rather than one after another: four providers in series is four
    # round trips of waiting on the first poll after a restart.
    results = await asyncio.gather(
        *(_reported_windows(agent, read) for agent, read in wanted)
    )
    for (agent, _), windows in zip(wanted, results):
        if windows:
            with contextlib.suppress(Exception):
                tracker.record_reported_windows(agent, windows)
    return {
        "agents": {
            agent: data
            for agent, data in tracker.snapshot().items()
            if agent in allowed
        }
    }


@app.post("/usage/sync")
async def sync_usage_now(request: Request) -> dict:
    """Re-read the providers' real usage figures now, rather than at the next turn.

    Codex is free (rollout log). Claude/Cursor/Kimi are the account-quota HTTP
    APIs; Claude still has an optional stream probe fallback when OAuth fails
    (`ANA_USAGE_PROBE`). See apps/server/app/usage_sync.py."""
    # "now" means now: the button exists because somebody wants the provider's
    # current figure, so the read cache above is dropped first.
    _usage_reads.clear()
    results = await sync_usage(
        request.app.state.usage_tracker,
        lambda: build_adapter(role="lead"),
        ai_route_key=await _ai_route_key(request),
    )
    return {"synced": results, "agents": request.app.state.usage_tracker.snapshot()}


class UsageEstimateUpdate(BaseModel):
    agent: str
    window: str
    utilization: float | None = None
    # When this window next resets, as an ISO-8601 instant. Optional: without
    # it the figure ages out one window length after entry, which assumes the
    # window started the moment it was typed.
    resets_at: datetime | None = None


def _epoch(moment: datetime | None) -> float | None:
    """ISO-8601 to epoch seconds. A value with no timezone is read as local
    time, which is what a browser's datetime-local input sends."""
    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment.timestamp()


@app.get("/usage/estimates")
async def usage_estimates(request: Request) -> dict:
    return {"estimates": request.app.state.usage_tracker.estimates()}


@app.put("/usage/estimates")
async def put_usage_estimate(request: Request, body: UsageEstimateUpdate) -> dict:
    try:
        request.app.state.usage_tracker.set_estimate(
            body.agent,
            body.window,
            body.utilization,
            resets_at=_epoch(body.resets_at),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"estimates": request.app.state.usage_tracker.estimates()}


@app.get("/threads")
async def threads(request: Request, limit: int = Query(default=50, ge=1, le=200)) -> dict:
    """Conversations to choose from in the sidebar, newest first, each with the
    workspace directory it runs in — per-thread isolation is otherwise
    invisible from the UI."""
    rows = await list_threads(request.app.state.pool, limit=limit)
    root = workspace_root()
    for row in rows:
        # create=False: listing must not materialize directories for threads
        # whose workspace was cleaned up.
        row["workspace"] = str(session_workspace(root, row["thread_id"], create=False))
    return {"threads": rows}


# How many tool-call records the transcript carries whole. Below this a thread
# is short enough that nothing is gained by trimming; above it, a reopened
# conversation was shipping every argument of every call it ever made —
# measured at 2.4 MB for a 50-turn thread, 1.9 MB of it tool inputs for cards
# that render collapsed.
LIGHT_TOOLS_OVER = 40
# Argument keys worth keeping in the trimmed form: between them they are what
# the one-line label in the transcript is built from (apps/web/src/lib/
# tool-display.ts), so a trimmed call still reads as the thing it ran.
TOOL_LABEL_KEYS = (
    "command",
    "task_name",
    "target",
    "message",
    "file_path",
    "filePath",
    "path",
    "pattern",
    "url",
    "query",
    "description",
)
MAX_TOOL_VALUE_CHARS = 200


def _light_tool_input(value) -> tuple[dict, bool]:
    """A tool call's arguments cut down to what the transcript shows, plus
    whether anything was left out.

    The full record stays in the audit log and comes back from the per-turn
    route below when someone opens the call."""
    if not isinstance(value, dict) or not value:
        return ({} if not isinstance(value, dict) else value), False
    kept: dict = {}
    dropped = False
    for key, raw in value.items():
        if key not in TOOL_LABEL_KEYS:
            dropped = True
            continue
        if isinstance(raw, str) and len(raw) > MAX_TOOL_VALUE_CHARS:
            kept[key] = raw[:MAX_TOOL_VALUE_CHARS] + "…"
            dropped = True
        elif isinstance(raw, (str, int, float, bool)) or raw is None:
            kept[key] = raw
        else:
            # A nested structure says nothing in one line of transcript.
            dropped = True
    if not kept:
        # Nothing recognizable: keep the first key so the row is not blank.
        first_key = next(iter(value))
        first = value[first_key]
        if isinstance(first, str):
            kept[first_key] = first[:MAX_TOOL_VALUE_CHARS]
        dropped = True
    return kept, dropped


def _lighten_tool(record) -> None:
    if not isinstance(record, dict):
        return
    trimmed, dropped = _light_tool_input(record.get("input"))
    record["input"] = trimmed
    if dropped:
        record["input_truncated"] = True


def _collapse_tool_runs(blocks, index: list[int]) -> list:
    """Replaces each run of consecutive tool blocks with one `tool_run`.

    The transcript already draws a run of calls as a single collapsed card, so
    what it needs per run is a count, how many were denied or are still
    pending, and the last command — not every argument of every call.

    `index` is a one-element counter shared across the turn: runs are numbered
    in the order they appear (the turn's own blocks, then each sub-agent's in
    turn), which is how the card asks for its rows later. A number rather
    than the call ids, because three thousand ids are themselves 130 KB of
    payload."""
    if not isinstance(blocks, list):
        return blocks
    collapsed: list = []
    run: list[dict] = []

    def flush() -> None:
        if not run:
            return
        last = run[-1]
        collapsed.append(
            {
                "kind": "tool_run",
                "run": {
                    "index": index[0],
                    "count": len(run),
                    "denied": sum(1 for r in run if r.get("verdict") == "deny"),
                    "pending": sum(1 for r in run if r.get("verdict") == "pending"),
                    "last_tool_name": last.get("tool_name"),
                    "last_label": _tool_label(last),
                },
            }
        )
        index[0] += 1
        run.clear()

    for block in blocks:
        if isinstance(block, dict) and block.get("kind") == "tool":
            record = block.get("tool")
            run.append(record if isinstance(record, dict) else {})
            continue
        flush()
        collapsed.append(block)
    flush()
    return collapsed


def _tool_label(record: dict) -> str:
    """The one line the collapsed card shows for a call: its command when it
    has one, its first string argument otherwise. The same choice the
    transcript makes (apps/web/src/lib/tool-display.ts), made here because the
    arguments it reads are what this payload is dropping."""
    value = record.get("input")
    if isinstance(value, dict):
        command = value.get("command")
        if isinstance(command, str) and command.strip():
            return command[:MAX_TOOL_VALUE_CHARS]
        for key in TOOL_LABEL_KEYS:
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return f"{key}: {candidate[:MAX_TOOL_VALUE_CHARS]}"
    return str(record.get("tool_name") or "도구")


def _lighten_turns(turns: list[dict]) -> None:
    """Takes the tool calls out of a page of history, in place.

    What is left is what the transcript draws before anybody clicks: text,
    notices, and one line per run of calls. The calls themselves come back
    from the per-turn route when a card is opened."""
    for turn in turns:
        meta = turn.get("meta") or {}
        blocks = meta.get("blocks") or []
        # One counter per turn: the detail route serves the same turn, and the
        # transcript numbers its runs the same way to find them.
        index = [0]
        if blocks:
            meta["blocks"] = _collapse_tool_runs(blocks, index)
            # The audit-derived list is a fallback for turns recorded before
            # blocks existed; with blocks on the turn it is the same calls a
            # second time.
            turn["tools"] = []
        else:
            for record in turn.get("tools") or []:
                _lighten_tool(record)
        for task in meta.get("subagents") or []:
            if not isinstance(task, dict):
                continue
            task_blocks = task.get("blocks") or []
            if task_blocks:
                task["blocks"] = _collapse_tool_runs(task_blocks, index)
                task["tools"] = []
            else:
                for record in task.get("tools") or []:
                    _lighten_tool(record)


def _count_tool_records(turns: list[dict]) -> int:
    total = 0
    for turn in turns:
        total += len(turn.get("tools") or [])
        meta = turn.get("meta") or {}
        total += sum(
            1
            for block in meta.get("blocks") or []
            if isinstance(block, dict) and block.get("kind") == "tool"
        )
        for task in meta.get("subagents") or []:
            if not isinstance(task, dict):
                continue
            total += len(task.get("tools") or [])
            total += sum(
                1
                for block in task.get("blocks") or []
                if isinstance(block, dict) and block.get("kind") == "tool"
            )
    return total


@app.get("/threads/{thread_id}/turns")
async def thread_turns(
    request: Request,
    thread_id: str,
    limit: int = Query(default=12, ge=1, le=200),
    before: Optional[int] = Query(default=None, ge=1),
) -> dict:
    """Past turns of one thread, oldest-first, so the browser can redraw the
    chat after a reload. The conversation itself already survives a refresh
    (CLI sessions plus LangGraph checkpoints); without this the screen came
    back empty while the agent still remembered everything.

    One page at a time, newest first, with `before` asking for the page above
    it: reopening a long conversation used to mean downloading and rebuilding
    every turn it ever had before anything appeared.

    `totals` is the whole thread's, not this page's — what the conversation
    cost does not depend on how much of it is on screen."""
    pool = request.app.state.pool
    # One row more than asked for: whether an older page exists is then a fact
    # about this query rather than arithmetic on counts that move.
    page = await thread_history(
        pool, thread_id=thread_id, limit=limit + 1, before_id=before
    )
    has_more = len(page) > limit
    # Oldest-first, so the extra row is the first one.
    turns = page[1:] if has_more else page
    totals = await thread_totals(pool, thread_id=thread_id)
    oldest_id = turns[0]["id"] if turns else None

    # Tool calls are not stored on the turn (the gate records them, and it runs
    # while the turn is still going), so they are attached here by time: every
    # audit row between the previous turn and this one belongs to this one.
    events = await audit.recent_events(pool, thread_id=thread_id, limit=500)
    by_call: dict[str, dict] = {}
    for event in sorted(events, key=lambda e: e["id"]):
        # Later rows for the same call (pending → decided) replace earlier ones.
        by_call[event["tool_use_id"] or f"row-{event['id']}"] = event

    previous_at = ""
    for turn in turns:
        turn["meta"].pop("context_checkpoint", None)
        turn["tools"] = [
            {
                "tool_use_id": event["tool_use_id"],
                "tool_name": event["tool_name"],
                "input": event["tool_input"] or {},
                "verdict": event["verdict"],
                "decided_by": event["decided_by"],
                "rule_id": event["rule_id"],
                "category": event["category"],
            }
            for event in sorted(by_call.values(), key=lambda e: e["created_at"])
            if previous_at < event["created_at"] <= turn["created_at"]
        ]
        previous_at = turn["created_at"]

    # Above a certain number of calls the arguments are the payload, and they
    # are arguments to cards that render collapsed. Trimmed here rather than
    # never recorded: the audit log and the per-turn route below still have
    # them whole.
    tool_records = _count_tool_records(turns)
    light = tool_records > LIGHT_TOOLS_OVER
    if light:
        _lighten_turns(turns)

    return {
        "thread_id": thread_id,
        "turns": turns,
        "totals": {"cost_usd": totals["cost_usd"], "tokens": totals["tokens"]},
        "turn_count": totals["turn_count"],
        "context": (await load_conversation_context(pool, thread_id)).meter() if before is None else None,
        "oldest_id": oldest_id,
        "has_more": has_more,
        # Says plainly whether a tool call's arguments in this payload are the
        # whole thing, so the transcript knows when to ask for one.
        "tools_trimmed": light,
    }


@app.get("/threads/{thread_id}/turns/{turn_id}")
async def thread_turn_detail(request: Request, thread_id: str, turn_id: int) -> dict:
    """One turn with nothing trimmed, for when someone opens a tool call the
    history payload only carried a label for."""
    pool = request.app.state.pool
    turn = await thread_turn(pool, thread_id=thread_id, turn_id=turn_id)
    if turn is None:
        raise HTTPException(status_code=404, detail="그런 턴이 없습니다")
    turn["meta"].pop("context_checkpoint", None)
    return {"thread_id": thread_id, "turn": turn}
