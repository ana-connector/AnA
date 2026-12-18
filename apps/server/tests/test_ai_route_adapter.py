import json
import shutil
import threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from packages.adapters import ai_route
from apps.server.app import websocket


@pytest.fixture(autouse=True)
def clear_model_cache():
    ai_route._models_cache.clear()
    yield
    ai_route._models_cache.clear()


def test_model_discovery_keeps_account_order_and_omits_fim(monkeypatch):
    calls = []

    def get_json(path, key):
        calls.append((path, key))
        return {"data": [
            {"id": "auto", "name": "Auto", "context_length": 1000000, "max_output": 128000},
            {"id": "coding/large", "name": "Coding Large", "input_modalities": ["text", "image"]},
            {"id": "fim", "chat": False},
        ]}

    monkeypatch.setattr(ai_route, "_get_json", get_json)
    models = ai_route.available_models("test-key")
    assert [model["id"] for model in models] == ["auto", "coding/large"]
    assert ai_route.available_models("test-key") == models
    assert calls == [("models", "test-key")]
    config = ai_route.provider_config(models)["airoute"]
    assert config["settings"]["baseURL"] == "https://aiapi.hoj.kr/api/v1"
    assert config["models"]["auto"]["limit"] == {"context": 1000000, "output": 128000}
    assert "fim" not in config["models"]


def test_model_discovery_identifies_its_http_client(monkeypatch):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("User-Agent"))
            body = b'{"data":[{"id":"gpt-6-luna"}]}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("AI_ROUTE_BASE_URL", f"http://127.0.0.1:{server.server_port}")
        assert ai_route.available_models("test-key")[0]["id"] == "gpt-6-luna"
        assert seen == ["AnA/0.2"]
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_account_catalog_replaces_unavailable_auto_model(monkeypatch, tmp_path):
    monkeypatch.setattr(websocket, "ANA_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("ANA_GOVERNANCE", "off")
    monkeypatch.setattr(websocket, "ai_route_models", lambda key: (
        {"id": "gpt-6-luna", "name": "GPT-6 Luna"},
        {"id": "claude-sonnet-5.5", "name": "Claude Sonnet 5.5"},
    ))
    monkeypatch.setattr(websocket, "opencode_mcp", lambda *args, **kwargs: set())

    adapter = websocket.build_ai_route_adapter(
        extra_env={"AI_ROUTE_API_KEY": "test-key"},
        workspace_dir=str(tmp_path), model="airoute/auto",
    )
    assert adapter.model == "airoute/gpt-6-luna"
    adapter.select_model("airoute/auto")  # reused adapter on a later turn
    assert adapter.model == "airoute/gpt-6-luna"
    adapter.select_model("airoute/claude-sonnet-5.5")
    assert adapter.model == "airoute/claude-sonnet-5.5"


def test_model_picker_excludes_saved_auto_when_account_lacks_it(monkeypatch):
    from packages.orchestrator import models

    monkeypatch.setattr(ai_route, "available_models", lambda key: ({"id": "gpt-6-luna"},))
    monkeypatch.setattr(models, "discover_kimi_models", lambda: ())
    monkeypatch.setattr(models, "discover_cursor_models", lambda: ())
    monkeypatch.setattr(models, "discover_opencode_models", lambda: ())

    catalog = models.model_catalog({"tapie": ["airoute/auto"]}, ai_route_key="test-key")
    assert catalog["tapie"] == ["airoute/gpt-6-luna"]


def test_ai_route_requires_its_own_key(monkeypatch, tmp_path):
    monkeypatch.setenv("ANA_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("AI_ROUTE_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="AI_ROUTE_API_KEY"):
        websocket.build_ai_route_adapter(extra_env={"TAPIE_API_KEY": "old-key"})


def test_ai_route_factory_writes_secret_free_provider_overlay(monkeypatch, tmp_path):
    monkeypatch.setattr(websocket, "ANA_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("ANA_GOVERNANCE", "off")
    monkeypatch.setattr(websocket, "ai_route_models", lambda key: ({"id": "auto", "name": "Auto"},))
    # Exercise the actual overlay writer, independent of which MCP servers are enabled.
    from packages.mcp.config_writer import write_opencode_mcp_config

    def write_overlay(role, home, **kwargs):
        write_opencode_mcp_config([], tmp_path, home, kwargs["providers"], kwargs.get("config_dir"))
        return set()

    monkeypatch.setattr(websocket, "opencode_mcp", write_overlay)
    adapter = websocket.build_ai_route_adapter(
        extra_env={"AI_ROUTE_API_KEY": "private-test-key"}, workspace_dir=str(tmp_path)
    )
    overlay = Path(adapter.env["OPENCODE_CONFIG"]).read_text()
    assert "private-test-key" not in overlay
    assert json.loads(overlay)["providers"]["airoute"]["settings"]["apiKey"] == "{env:AI_ROUTE_API_KEY}"
    assert adapter.model == "airoute/auto"
    assert adapter.env["AI_ROUTE_API_KEY"] == "private-test-key"
    assert "DATABASE_URL" not in adapter.env


def test_ai_route_worker_does_not_rewrite_lead_overlay(monkeypatch, tmp_path):
    from packages.mcp.config_writer import write_opencode_mcp_config

    monkeypatch.setattr(websocket, "ANA_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("ANA_GOVERNANCE", "off")
    monkeypatch.setattr(websocket, "ai_route_models", lambda key: ({"id": "auto"},))

    def write_overlay(role, home, **kwargs):
        write_opencode_mcp_config([], tmp_path, home, kwargs["providers"], kwargs["config_dir"])
        return set()

    monkeypatch.setattr(websocket, "opencode_mcp", write_overlay)
    lead = websocket.build_ai_route_adapter(extra_env={"AI_ROUTE_API_KEY": "key"}, role="lead")
    lead_path = Path(lead.env["OPENCODE_CONFIG"])
    before = lead_path.stat().st_mtime_ns
    worker = websocket.build_ai_route_adapter(extra_env={"AI_ROUTE_API_KEY": "key"}, role="worker")
    assert lead.env["OPENCODE_CONFIG"] != worker.env["OPENCODE_CONFIG"]
    assert lead_path.stat().st_mtime_ns == before
    assert Path(worker.env["OPENCODE_CONFIG"]).exists()


def test_ai_route_docker_exec_receives_key(monkeypatch, tmp_path):
    monkeypatch.setattr(websocket, "ANA_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("ANA_GOVERNANCE", "off")
    monkeypatch.setattr(websocket, "ai_route_models", lambda key: ({"id": "auto"},))
    monkeypatch.setattr(websocket, "opencode_mcp", lambda *args, **kwargs: set())
    adapter = websocket.build_ai_route_adapter(
        extra_env={"AI_ROUTE_API_KEY": "private-test-key"},
        workspace_dir=str(tmp_path),
        command_prefix=["docker", "exec", "-i", "workspace-container"],
    )
    assert adapter.command_prefix[-1] == "workspace-container"
    assert "AI_ROUTE_API_KEY=private-test-key" in adapter.command_prefix


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("opencode") is None, reason="OpenCode CLI unavailable")
@pytest.mark.parametrize("prompt", ["Reply OK", "긴 인계 내용\n" * 20000], ids=["short", "large"])
async def test_ai_route_uses_chat_completions_with_open_code(monkeypatch, tmp_path, prompt):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers.get("Authorization"), None))
            body = {"object": "list", "data": [{"id": "auto", "name": "Auto"},
                                                {"id": "fim", "chat": False}]}
            raw = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, self.headers.get("Authorization"), body))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for chunk in (
                {"id": "x", "object": "chat.completion.chunk", "model": "auto", "choices": [
                    {"index": 0, "delta": {"role": "assistant", "content": "OK"}, "finish_reason": None}]},
                {"id": "x", "object": "chat.completion.chunk", "model": "auto", "choices": [
                    {"index": 0, "delta": {}, "finish_reason": "stop"}]},
            ):
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("AI_ROUTE_BASE_URL", f"http://127.0.0.1:{server.server_port}/api/v1")
        monkeypatch.setenv("ANA_GOVERNANCE", "off")
        monkeypatch.setattr(websocket, "ANA_STATE_DIR", str(tmp_path))
        monkeypatch.setattr(websocket, "opencode_mcp", lambda *args, **kwargs: set())
        from packages.mcp.config_writer import write_opencode_mcp_config

        def write_overlay(role, home, **kwargs):
            write_opencode_mcp_config([], tmp_path, home, kwargs["providers"], kwargs.get("config_dir"))
            return set()

        monkeypatch.setattr(websocket, "opencode_mcp", write_overlay)
        adapter = websocket.build_ai_route_adapter(
            extra_env={"AI_ROUTE_API_KEY": "private-test-key"}, workspace_dir=str(tmp_path)
        )
        try:
            events = [event async for event in adapter.run_stream(prompt)]
        finally:
            await adapter.terminate()
        assert events[-1].type == "result" and events[-1].text == "OK"
        assert events[-1].cost_usd is None
        assert any(event.type == "text" and event.text == "OK" for event in events)
        assert any(path == "/api/v1/models" for path, _, _ in requests)
        posts = [(path, auth, body) for path, auth, body in requests if body is not None]
        assert posts and all(path == "/api/v1/chat/completions" for path, _, _ in posts)
        assert all(auth == "Bearer private-test-key" and body["model"] == "auto"
                   for _, auth, body in posts)
        assert prompt in json.dumps(posts[0][2]["messages"], ensure_ascii=False).replace("\\n", "\n")
    finally:
        server.shutdown()
        thread.join(timeout=5)
