"""Durable task state and GitHub review records."""
import asyncio
import json

import httpx
import pytest

from apps.server.app.workspace_dev_store import persist_task, recent_tasks
from apps.server.app import workspace_github
from packages.governance.session import GateRegistry
from packages.orchestrator.workspaces import create_workspace, run_workspace_migrations


@pytest.mark.asyncio
async def test_task_state_survives_completion_and_reused_plan_ids(db_pool):
    await run_workspace_migrations(db_pool)
    workspace = await create_workspace(db_pool, name="review task state")
    await persist_task(db_pool, workspace.id, "prompt-one", {
        "id": "verify", "title": "Test", "status": "running",
    })
    await persist_task(db_pool, workspace.id, "prompt-one", {
        "id": "verify", "status": "done", "merge": {"status": "empty"},
    })
    await persist_task(db_pool, workspace.id, "prompt-two", {
        "id": "verify", "title": "Again", "status": "running",
    })

    records = {record["client_id"]: record for record in await recent_tasks(db_pool, workspace.id)}
    assert records["prompt-one"]["title"] == "Test"
    assert records["prompt-one"]["status"] == "done"
    assert records["prompt-one"]["merge"] == {"status": "empty"}
    assert records["prompt-two"]["status"] == "running"


@pytest.mark.asyncio
async def test_pending_inbox_clears_when_the_request_is_answered():
    registry = GateRegistry()
    ready = asyncio.Event()

    async def send(_frame):
        ready.set()

    session = registry.register("review-thread", send)
    session.workspace_name = "Review"
    waiting = asyncio.create_task(registry.request_approval(session, {"tool_name": "review"}))
    await ready.wait()
    request, = registry.pending_requests()
    assert request["thread_id"] == "review-thread"
    assert request["kind"] == "approval"
    assert registry.resolve_approval(session, request["id"], "allow")
    await waiting
    assert registry.pending_requests() == []


@pytest.mark.asyncio
async def test_github_uses_the_expected_repo_and_merge_sha(monkeypatch):
    real_client = httpx.AsyncClient

    def transport(request):
        assert request.url.host == "api.github.com"
        assert request.headers["Authorization"] == "Bearer fixture-github-token"
        if request.method == "POST":
            assert request.url.path == "/repos/example/review/pulls"
            assert json.loads(request.content) == {
                "title": "Review", "head": "feature", "base": "main", "body": "Reviewed diff",
            }
            return httpx.Response(201, json={"number": 7})
        assert request.method == "PUT"
        assert request.url.path == "/repos/example/review/pulls/7/merge"
        assert json.loads(request.content) == {"sha": "fixture-sha"}
        return httpx.Response(200, json={"merged": True, "sha": "fixture-merge"})

    monkeypatch.setenv("ANA_GITHUB_TOKEN", "fixture-github-token")
    monkeypatch.setattr(workspace_github.httpx, "AsyncClient", lambda **kwargs: real_client(
        **kwargs, transport=httpx.MockTransport(transport),
    ))

    opened = await workspace_github.github("POST", "/repos/example/review/pulls", payload={
        "title": "Review", "head": "feature", "base": "main", "body": "Reviewed diff",
    })
    merged = await workspace_github.github(
        "PUT", f"/repos/example/review/pulls/{opened['number']}/merge",
        payload={"sha": "fixture-sha"},
    )
    assert merged["merged"]
