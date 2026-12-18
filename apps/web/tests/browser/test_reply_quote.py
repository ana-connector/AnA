"""Select rendered reply text on the real chat page with mocked HTTP and WebSocket APIs."""
import json
import os
import re
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3211")
FIRST = "First selected line."
SECOND = "Second selected line."
OLDER = "Older answer."
CONTEXT = {"limit": 1000, "recent_tokens": 0, "summary_tokens": 0, "compacted": False}


def test_reply_quote():
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        page = browser.new_page(viewport={"width": 1100, "height": 850}, reduced_motion="reduce")
        errors = []
        sent = []
        sockets = {}
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)

        def turn(turn_id, prompt, response, blocks):
            return {"id": turn_id, "prompt": prompt, "response": response, "agent": "codex",
                    "created_at": "2026-12-17T10:00:00Z", "meta": {"blocks": blocks}}

        def http(route):
            path = urlsplit(route.request.url).path
            if route.request.is_navigation_request():
                route.continue_()
            elif path.endswith("/threads/quote-a/turns"):
                route.fulfill(json={"context": CONTEXT, "turns": [
                    turn(1, "Earlier prompt", OLDER, [{"kind": "text", "text": OLDER}]),
                    turn(2, "Fixture prompt", FIRST + "\n" + SECOND, [
                        {"kind": "text", "text": FIRST},
                        {"kind": "notice", "text": "Unrelated notice"},
                        {"kind": "text", "text": SECOND},
                    ]),
                ]})
            elif path.endswith("/turns"):
                route.fulfill(json={"turns": []})
            elif path.endswith("/models"):
                route.fulfill(json={"agents": ["codex"], "tiers": ["Medium"],
                                    "lead": [{"tier": "Medium", "agent": "codex"}]})
            else:
                route.fulfill(json={"workspaces": [], "tasks": [], "requests": [], "agents": {}})

        def chat(socket):
            session = parse_qs(urlsplit(socket.url).query)["workspace"][0]
            sockets[session] = socket
            socket.on_message(lambda message: sent.append((session, json.loads(message))))

        def ack(frame, accepted=True):
            session, payload = frame
            sockets[session].send(json.dumps({"type": "prompt_ack", "client_id": payload["client_id"],
                                              "accepted": accepted}))

        page.route(re.compile(r"/(?:threads|workspaces|settings|development|models|usage|agents)(/|\?|$)"), http)
        page.route_web_socket(re.compile(r"/ws/chat\?workspace="), chat)
        page.goto(f"{BASE}/quote-a?pane=1")
        editor = page.get_by_role("textbox", name="메시지 입력")
        action = page.get_by_role("button", name="질문하기", exact=True)
        preview = page.get_by_role("figure", name="답변 인용")
        send = page.get_by_role("button", name="메시지 보내기")
        meter = page.get_by_role("button", name=re.compile("대화 컨텍스트 예산"))

        def drag(start, end=None):
            # Select through real mouse input, from before the first glyph to
            # after the last glyph on the given rendered lines.
            range_rect = """el => {
                const range = document.createRange();
                range.selectNodeContents(el);
                return range.getBoundingClientRect().toJSON();
            }"""
            start_rect = page.get_by_text(start, exact=True).evaluate(range_rect)
            end_rect = start_rect if end is None else page.get_by_text(end, exact=True).evaluate(range_rect)
            page.mouse.move(start_rect["left"] + 0.2, (start_rect["top"] + start_rect["bottom"]) / 2)
            page.mouse.down()
            page.mouse.move(end_rect["right"] + 1, (end_rect["top"] + end_rect["bottom"]) / 2, steps=12)
            expect(action).to_have_count(0)
            page.mouse.up()

        expect(page.locator(".conversation-layout")).to_have_count(1)
        expect(page.get_by_text(SECOND, exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="단계 선택 · Medium")).to_be_visible()
        editor.fill("Existing draft")
        expect(meter).to_have_accessible_name("대화 컨텍스트 예산, 5 / 1,000 토큰 사용")
        drag(OLDER, FIRST)
        expect(action).to_have_count(0)
        page.evaluate("window.getSelection().removeAllRanges()")
        drag(FIRST)
        expect(action).to_be_visible()
        page.evaluate("window.getSelection().removeAllRanges()")
        expect(action).to_have_count(0)

        drag(FIRST, SECOND)
        expect(action).to_be_visible()

        def check_placement():
            expect(action).to_be_visible()
            # ResizeObserver and the scroll listener update the popup on the next frame.
            page.wait_for_function("""() => {
                const button = [...document.querySelectorAll('button')].find(el => el.textContent.trim() === '질문하기');
                const selection = window.getSelection();
                return button && selection.rangeCount && Math.abs(button.getBoundingClientRect().top -
                    selection.getRangeAt(0).getBoundingClientRect().bottom - 8) < 1;
            }""")

        check_placement()
        page.set_viewport_size({"width": 1050, "height": 800})
        check_placement()
        action.click()
        expect(editor).to_be_focused()
        expect(editor).to_have_value("Existing draft")
        expect(preview.locator("blockquote")).to_have_js_property("textContent", FIRST + "\n" + SECOND)
        quoted = f"> {FIRST}\n> {SECOND}\n\nExisting draft"
        tokens = (len(quoted.encode()) + 2) // 3
        expect(meter).to_have_accessible_name(f"대화 컨텍스트 예산, {tokens} / 1,000 토큰 사용")
        assert preview.bounding_box()["y"] < editor.bounding_box()["y"]
        preview.get_by_role("button", name="인용 제거").click()
        expect(preview).to_have_count(0)
        expect(editor).to_have_value("Existing draft")

        drag(FIRST, SECOND)
        action.click()
        editor.press("Enter")
        expect(send).to_be_disabled()
        editor.press("Enter")
        assert len(sent) == 1
        assert sent[0][0] == "quote-a" and sent[0][1]["prompt"] == quoted
        assert sent[0][1]["tier"] == "Medium"

        # Disconnect before acknowledgment: keep both fields, retry with the
        # same client ID, and handle the server's duplicate acknowledgment.
        sockets["quote-a"].close(code=1011, reason="fixture disconnect")
        expect(editor).to_have_value("Existing draft")
        expect(preview).to_be_visible()
        expect(page.get_by_text("전송 실패 · 다시 보내기")).to_be_visible(timeout=10000)
        send.click()
        expect(send).to_be_disabled()
        assert sent[1] == sent[0]
        editor.fill("Later draft")
        drag(FIRST)
        action.click()
        ack(sent[1], accepted=False)
        expect(send).to_be_enabled()
        expect(editor).to_have_value("Later draft")
        expect(preview.locator("blockquote")).to_have_text(FIRST)

        editor.fill("")
        send.click()
        expect(send).to_be_disabled()
        assert sent[2][1]["prompt"] == f"> {FIRST}"
        ack(sent[2])
        expect(preview).to_have_count(0)

        page.set_viewport_size({"width": 375, "height": 720})
        drag(SECOND)
        expect(action).to_be_visible()
        box = action.bounding_box()
        assert 8 <= box["x"] and box["x"] + box["width"] <= 367
        action.click()
        expect(preview).to_be_visible()
        page.goto(f"{BASE}/quote-b?pane=1")
        expect(page.get_by_role("button", name="단계 선택 · Medium")).to_be_visible()
        expect(page.get_by_text("연결 중 · 초안 저장됨")).to_have_count(0)
        expect(preview).to_have_count(0)
        expect(editor).to_have_value("")
        expect(send).to_be_disabled()
        editor.fill("Ordinary message")
        send.click()
        expect(send).to_be_disabled()
        assert sent[3][0] == "quote-b" and sent[3][1]["prompt"] == "Ordinary message"
        ack(sent[3])
        expect(editor).to_have_value("")
        assert not errors, errors


if __name__ == "__main__":
    test_reply_quote()
    print("PASS reply drag, placement, preview, removal, WebSocket retry, edits, quote-only, and session isolation")
