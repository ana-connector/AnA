"""Exercise the chat stopwatch with mocked HTTP history and WebSocket frames."""
import json
import os
import re
import time

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3211")
SESSION = "stopwatch-fixture"


def test_work_stopwatch():
    with sync_playwright() as p:
        chromium = os.environ.get("ANA_TEST_CHROMIUM")
        browser = p.chromium.launch(executable_path=chromium)
        page = browser.new_page()
        sockets = []
        turns = []
        detail_requests = []
        server_now = time.time() - 3600  # Server and browser clocks need not agree.

        def http(route):
            path = route.request.url.split("?")[0]
            if path.endswith(f"/threads/{SESSION}/turns"):
                route.fulfill(json={"turns": turns})
            elif f"/threads/{SESSION}/turns/" in path:
                detail_requests.append(path)
                route.fulfill(status=404)
            else:
                route.fulfill(json={"workspaces": []})

        def send(frame):
            sockets[-1].send(json.dumps(frame))

        prompt = {"type": "prompt", "text": "Inspect the project", "agent": "opencode",
                  "client_id": "test-turn", "started_at": server_now - 20}

        def tool(name, started, ended=None):
            return {"type": "tool", "tool": {
                "tool_use_id": name, "tool_name": name, "input": {}, "verdict": "allow",
                "started_at_ms": started, "ended_at_ms": ended,
            }}

        bash = tool("Bash", 1, 1501)
        read_started = tool("read_file", 6000)
        read_finished = tool("read_file", 6000, 6200)
        gap = {"type": "reasoning", "text": "Thinking between calls"}
        answer = {"type": "text", "text": "Final answer"}

        def socket(route):
            sockets.append(route)
            server_time = server_now + len(sockets) - 1
            send({"type": "thread_id", "text": SESSION, "server_now": server_time, "running": not turns})
            if len(sockets) == 2:
                send({"type": "replay", "frames": [prompt, bash, gap, read_finished, answer]})
            elif len(sockets) == 1:
                send(prompt)
                send(bash)

        page.route(re.compile(r"/(?:threads|workspaces|settings|routing|usage|agents)(/|\?|$)"),
                   lambda route: route.continue_() if route.request.is_navigation_request() else http(route))
        page.route_web_socket(re.compile(r"[?&]workspace=stopwatch-fixture"), socket)
        page.goto(f"{BASE}/{SESSION}")
        first = page.locator("[data-tool-active=true]")
        expect(first.locator(".lattice-loader__timer")).to_have_text(re.compile(r"2\d\.\ds"))
        send(gap)
        expect(page.get_by_text("Thinking between calls", exact=True)).to_be_visible()
        expect(first.locator(".lattice-loader__timer")).to_have_text(re.compile(r"2\d\.\ds"))
        send(read_started)
        expect(page.locator("[data-tool-active]")).to_have_count(2)
        work = page.locator("[data-tool-active]").last
        work.get_by_role("button", name="작업 1회 · 실행 중").click()
        expect(work.locator(".call-chip")).to_have_attribute("data-status", "running")
        send(read_finished)
        expect(work.locator(".call-chip")).to_have_attribute("data-status", "done")
        send(answer)
        expect(work).to_have_attribute("data-tool-active", "true")
        expect(work.locator(".lattice-loader__timer")).to_have_text(re.compile(r"2\d\.\ds"))

        page.reload()
        expect(page.get_by_text("Final answer", exact=True)).to_be_visible()
        expect(work.locator(".lattice-loader__timer")).to_have_text(re.compile(r"2\d\.\ds"))
        send({"type": "error", "text": "Fixture failed", "duration_ms": 24500})
        expect(page.get_by_text("⚠️ Fixture failed", exact=True)).to_be_visible()
        expect(work).to_have_attribute("data-tool-active", "false")
        expect(work.locator(".lattice-loader__timer")).to_have_text("24.5s")

        historical = {"id": 1, "prompt": "Saved work", "response": "Final answer",
                      "agent": "opencode", "created_at": "2026-12-17T10:00:00Z", "meta": {
                          "duration_ms": 24500,
                          "blocks": [{"kind": "tool_run", "run": {
                              "index": 0, "count": 1, "denied": 0, "pending": 0, "last_label": "read_file",
                          }}, {"kind": "text", "text": "Final answer"}],
                      }}
        turns[:] = [historical, {**historical, "id": 2, "prompt": "Legacy work",
                                 "meta": {"blocks": historical["meta"]["blocks"]}}]
        page.reload()
        cards = page.locator("[data-tool-active]")
        expect(cards).to_have_count(2)
        expect(cards.first.get_by_role("button", name="작업 1회")).to_have_attribute("aria-expanded", "false")
        expect(cards.first.locator(".lattice-loader__timer")).to_have_text("24.5s")
        expect(cards.last.locator(".lattice-loader__timer")).to_have_count(0)
        assert not detail_requests


if __name__ == "__main__":
    test_work_stopwatch()
    print("PASS mixed tools, gaps, final text, replay, failure, and collapsed history")
