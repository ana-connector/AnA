"""MCP tool that lets a lead run one task through ANA's shared routing table."""
import json
import os
import sys
import urllib.request

TOOL_NAME = "run_task"
TOOL = {
    "name": TOOL_NAME,
    "description": (
        "Run one delegated task using the shared routing table. The default "
        "is the same tier and model as the lead. Use the optional tier to override it. "
        "Start with a short Korean title "
        "and a self-contained English prompt. The call returns a task_id "
        "immediately. Continue serving the user; ANA will send the completion "
        "report as a new turn. Use task_id only to inspect the same task."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Short task title in Korean"},
            "prompt": {"type": "string", "description": "Self-contained worker instruction"},
            "name": {"type": "string", "description": "Optional human-readable name for the persistent task branch; defaults to title"},
            "branch": {"type": "string", "description": "Optional exact Git branch name; Git validates it and an existing name is rejected"},
            "verify": {"type": "string", "description": "Executable acceptance check, run by ANA before completion"},
            "tier": {"type": "string", "description": "Optional exact configured routing tier name for this task"},
            "task_id": {"type": "string", "description": "ID returned while running; resumes waiting for that same task"},
        },
        "required": [],
    },
}


# The lead's wait on a worker is no longer a deadline. ANA decides when a
# worker is finished or gone — it watches the worker's activity and answers as
# soon as either happens (packages/orchestrator/activity.py) — so this only has
# to outlast a long, healthy task. The old value here was 1800: a worker three
# commands from committing was reported to the lead as a timeout at the
# half-hour mark, and the lead then redid its work by hand.
_DEFAULT_TIMEOUT_SECONDS = 86400.0


def _timeout() -> float:
    try:
        return max(1.0, float(os.environ.get("ANA_DELEGATE_HTTP_TIMEOUT",
                                             _DEFAULT_TIMEOUT_SECONDS)))
    except ValueError:
        return _DEFAULT_TIMEOUT_SECONDS


def _call(arguments: dict) -> dict:
    title = str(arguments.get("title") or "").strip()
    prompt = str(arguments.get("prompt") or "").strip()
    task_id = str(arguments.get("task_id") or "").strip()
    name = str(arguments.get("name") or "").strip()
    branch = str(arguments.get("branch") or "").strip()
    tier = str(arguments.get("tier") or "").strip()
    if not task_id and (not title or not prompt):
        return {"content": [{"type": "text", "text": "title and prompt, or task_id, are required"}], "isError": True}
    request = urllib.request.Request(
        (os.environ.get("ANA_GATE_URL") or "http://127.0.0.1:8000").rstrip("/")
        + "/gate/delegate",
        data=json.dumps({"title": title, "prompt": prompt, "task_id": task_id,
                         "name": name, "branch": branch,
                         **({"verify": str(arguments["verify"])} if arguments.get("verify") else {}),
                         **({"tier": tier} if tier else {})}).encode("utf-8"),
        headers={
            "content-type": "application/json",
            "x-ana-gate-token": os.environ.get("ANA_GATE_TOKEN", ""),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=_timeout()) as response:
            result = json.load(response)
    except Exception as exc:  # The lead needs a tool result it can explain.
        return {"content": [{"type": "text", "text": f"worker request failed: {exc}"}], "isError": True}
    # An error carries the worker's partial output when it left any: a worker
    # ANA gave up on has usually done real work, and "failed" on its own is what
    # sent the lead off to repeat it.
    if result.get("status") == "running":
        message = (
            f"하위 작업이 진행 중입니다. task_id={result['task_id']}. "
            "완료 보고가 새 대화 턴으로 전달됩니다. 그동안 다른 사용자 지시를 처리할 수 있습니다."
        )
    elif result.get("status") == "done":
        message = result.get("output") or "Worker returned no output"
    else:
        message = "\n\n".join(
            part for part in (result.get("error"), result.get("output")) if part
        ) or "Worker returned no output"
    return {"content": [{"type": "text", "text": message}],
            "isError": result.get("status") not in ("running", "done")}


def handle(message: dict) -> dict | None:
    method = message.get("method")
    message_id = message.get("id")
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": message_id, "result": {
            "protocolVersion": (message.get("params") or {}).get("protocolVersion") or "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "ana-delegate", "version": "1.0.0"},
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": message_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": message_id, "result": {"tools": [TOOL]}}
    if method == "tools/call":
        params = message.get("params") or {}
        if params.get("name") != TOOL_NAME:
            return {"jsonrpc": "2.0", "id": message_id,
                    "error": {"code": -32602, "message": "unknown tool"}}
        return {"jsonrpc": "2.0", "id": message_id,
                "result": _call(params.get("arguments") or {})}
    return {"jsonrpc": "2.0", "id": message_id,
            "error": {"code": -32601, "message": "unknown method"}}


def main() -> None:
    for line in sys.stdin:
        try:
            result = handle(json.loads(line))
            if result is not None:
                print(json.dumps(result, ensure_ascii=False), flush=True)
        except Exception as exc:  # Keep the stdio server alive after bad input.
            print(json.dumps({"jsonrpc": "2.0", "id": None,
                              "error": {"code": -32603, "message": str(exc)}}), flush=True)


if __name__ == "__main__":
    main()
