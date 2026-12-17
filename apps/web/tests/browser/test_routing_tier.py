"""Per-conversation routing preferences, with mocked HTTP and WebSocket APIs."""
import json
import os
import re
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3211")
TIERS = ["Low", "Medium", "High"]


with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page()
    errors = []
    sent = []
    configured = TIERS
    page.on("pageerror", lambda error: errors.append(str(error)))

    def record_console_error(message):
        if message.type == "error":
            errors.append(f"{message.text} ({message.location['url']})")

    page.on("console", record_console_error)

    def models(route):
        route.fulfill(json={
            "agents": ["codex"],
            "tiers": TIERS,
            "lead": [{"tier": tier, "agent": "codex", "model": None, "effort": None} for tier in configured],
        })

    def chat_socket(socket):
        session = parse_qs(urlsplit(socket.url).query)["workspace"][0]

        def receive(message):
            frame = json.loads(message)
            sent.append((session, frame["tier"]))
            socket.send(json.dumps({"type": "prompt_ack", "client_id": frame["client_id"], "accepted": True}))

        socket.on_message(receive)

    page.route("**/models", models)
    page.route("**/workspaces", lambda route: route.fulfill(json={"workspaces": []}))
    page.route("**/threads/*/turns?*", lambda route: route.fulfill(json={"turns": []}))
    page.route("**/workspaces/*/development/tasks", lambda route: route.fulfill(json={"tasks": []}))
    page.route("**/development/pending", lambda route: route.fulfill(json={"requests": []}))
    page.route("**/workspaces/capabilities", lambda route: route.fulfill(json={"containers": False}))
    page.route("**/usage", lambda route: route.fulfill(json={"agents": {}}))
    page.route_web_socket(re.compile(r"/ws/chat\?workspace="), chat_socket)

    def tier_button(tier):
        return page.get_by_role("button", name=f"단계 선택 · {tier}", exact=True)

    def select_tier(current, key, expected):
        tier_button(current).click()
        slider = page.get_by_role("slider", name="라우팅 단계")
        slider.press(key)
        expect(slider).to_have_attribute("aria-valuetext", expected)
        slider.press("Escape")
        expect(tier_button(expected)).to_be_visible()

    def send(session, tier):
        editor = page.get_by_role("textbox", name="메시지 입력")
        editor.fill("routing regression")
        page.get_by_role("button", name="메시지 보내기").click()
        expect(editor).to_have_value("")
        assert sent[-1] == (session, tier), sent

    page.goto(f"{BASE}/routing-a")
    select_tier("Medium", "Home", "Low")
    page.goto(f"{BASE}/routing-b")
    select_tier("Medium", "End", "High")
    assert not sent  # Both selections must persist without a send.

    page.goto(f"{BASE}/routing-a")
    expect(tier_button("Low")).to_be_visible()
    page.reload()
    expect(tier_button("Low")).to_be_visible()
    send("routing-a", "Low")

    configured = ["Medium", "High"]
    page.evaluate("window.dispatchEvent(new Event('ana:composer-routing-changed'))")
    expect(tier_button("Medium")).to_be_visible()
    send("routing-a", "Medium")
    page.reload()
    expect(tier_button("Medium")).to_be_visible()

    configured = TIERS
    page.reload()
    expect(tier_button("Low")).to_be_visible()  # Fallback did not replace the saved tier.
    page.goto(f"{BASE}/routing-b")
    expect(tier_button("High")).to_be_visible()
    send("routing-b", "High")

    page.add_init_script("""(() => {
        for (const method of ['getItem', 'setItem']) {
            const original = Storage.prototype[method];
            Storage.prototype[method] = function (key, ...args) {
                if (key.startsWith('ana:chat-routing-tier:')) throw new DOMException('Blocked', 'SecurityError');
                return original.call(this, key, ...args);
            };
        }
    })();""")
    page.goto(f"{BASE}/routing-a")
    select_tier("Medium", "End", "High")
    send("routing-a", "High")

    assert not errors, errors
    browser.close()

print("PASS routing tier isolation, reload, fallback, restoration, blocked storage, and submitted tier")
