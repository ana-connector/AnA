from types import SimpleNamespace

import pytest

from apps.server.app import websocket
from packages.orchestrator.workspaces import WorkspacePathError


async def test_deleted_branch_is_not_silently_adopted(monkeypatch):
    async def no_secrets(*args):
        return []

    async def missing_branch(*args):
        raise WorkspacePathError("삭제된 브랜치")

    monkeypatch.setattr(websocket, "load_secrets", no_secrets)
    monkeypatch.setattr(websocket, "ensure_workspace", missing_branch)
    app = SimpleNamespace(state=SimpleNamespace(pool=None, secret_cipher=None))
    with pytest.raises(WorkspacePathError, match="삭제된 브랜치"):
        await websocket.prepare_conversation(app, "project--deleted")
