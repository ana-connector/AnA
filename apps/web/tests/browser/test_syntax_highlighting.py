"""Exercise syntax highlighting on real chat, file, and review routes with fixture API data."""
import json
import os
import re
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

WEB = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3211")
SESSION = "syntax-fixture"
SOURCE = '\tconst value = "<&>";  \r\n// second line\n\r\n'
REPLY = 'Inline `const`\n\n```TS\n  const value = "<&>";  \n\n```\n\n```unknown\nconst value = 42;\n```\n\n```\nconst value = 43;\n```'
PATCH = '@@ -1,4 +1,4 @@\n /* start\n- * old\n+ * new\n */\n const value = 12;\n'


def test_syntax_highlighting():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        context = browser.new_context(permissions=["clipboard-read", "clipboard-write"], color_scheme="light")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        content, revision = SOURCE, "initial"
        attempts = []

        def api(route):
            nonlocal content, revision
            url = urlparse(route.request.url)
            path = url.path
            if path == f"/threads/{SESSION}/turns":
                route.fulfill(json={"turns": [{"id": 1, "prompt": "Show code", "response": REPLY,
                                              "agent": "opencode", "created_at": "2026-12-17T10:00:00Z"}]})
            elif path.endswith("/files/content"):
                filename = parse_qs(url.query)["path"][0]
                if route.request.method == "PUT":
                    body = route.request.post_data_json
                    attempts.append(body)
                    if body["revision"] != revision:
                        route.fulfill(status=409, json={"detail": "file changed"})
                    else:
                        content, revision = body["content"], "saved"
                        route.fulfill(json={"revision": revision})
                else:
                    fixture = {"notes.unknown": SOURCE, "Dockerfile": "FROM alpine:3\n", "long.ts": "const x = 123;\n" * 4000}
                    route.fulfill(json={"revision": revision, "content": fixture.get(filename, content)})
            elif path.endswith("/development/changes"):
                route.fulfill(json={"files": [{"path": "example.ts", "index": " ", "working": "M"}]})
            elif path.endswith("/development/diff"):
                route.fulfill(json={"patch": PATCH})
            elif path.endswith("/development/remote"):
                route.fulfill(json={"url": "", "upstream": "", "ahead": None, "behind": None})
            elif path.endswith("/development"):
                route.fulfill(json={"settings": {}, "activity": [], "tasks": [], "processes": [], "terminal_enabled": False})
            else:
                route.fulfill(json={"workspaces": []})

        page.route(re.compile(r"/(?:threads|workspaces|settings|routing|usage|agents)(/|\?|$)"),
                   lambda route: route.continue_() if route.request.is_navigation_request() else api(route))
        page.route_web_socket(re.compile(rf"[?&]workspace={SESSION}"), lambda ws: ws.send(json.dumps({
            "type": "thread_id", "text": SESSION, "running": False,
        })))

        page.goto(f"{WEB}/{SESSION}")
        answer = page.locator("[data-answer-text]")
        blocks = answer.locator("pre code")
        keyword = blocks.first.locator('[data-syntax="keyword"]')
        string = blocks.first.locator('[data-syntax="string"]')
        expect(keyword).to_have_text("const")
        expect(string).to_have_text('"<&>"')
        assert blocks.first.text_content() == '  const value = "<&>";  \n\n'
        selected, raw_range = blocks.first.evaluate("""node => {
            const range = document.createRange();
            range.selectNodeContents(node);
            window.getSelection().removeAllRanges();
            window.getSelection().addRange(range);
            const text = window.getSelection().toString();
            window.getSelection().removeAllRanges();
            return [text, range.toString()];
        }""")
        assert raw_range == '  const value = "<&>";  \n\n'
        assert selected.strip() == 'const value = "<&>";', repr(selected)
        expect(answer.locator("p code [data-syntax]")).to_have_count(0)
        expect(blocks.nth(1).locator("[data-syntax]")).to_have_count(0)
        expect(blocks.nth(2).locator("[data-syntax]")).to_have_count(0)
        expect(keyword).not_to_have_css("color", string.evaluate("node => getComputedStyle(node).color"))
        light = keyword.evaluate("node => getComputedStyle(node).color")
        page.emulate_media(color_scheme="dark")
        expect(keyword).not_to_have_css("color", light)
        page.get_by_role("button", name="응답 복사").click()
        assert page.evaluate("navigator.clipboard.readText()") == REPLY

        file_url = f"{WEB}/files/{SESSION}"
        page.goto(f"{file_url}/example.ts")
        preview = page.locator("pre").filter(has_text="second line")
        expect(preview.locator('[data-syntax="keyword"]')).to_have_text("const")
        assert preview.text_content() == SOURCE
        page.get_by_role("button", name="편집", exact=True).click()
        field = page.get_by_role("textbox", name="example.ts 편집")
        mirror = page.locator('.source-editor pre[aria-hidden="true"]')
        expect(mirror.locator('[data-syntax="keyword"]')).to_have_text("const")
        lf = SOURCE.replace("\r\n", "\n")
        expect(field).to_have_value(lf)
        expect(page.get_by_role("button", name="저장", exact=True)).to_be_disabled()
        index = lf.index("value")
        field.focus()
        field.evaluate("(node, start) => node.setSelectionRange(start, start + 5)", index)
        page.keyboard.press("Control+c")
        assert page.evaluate("navigator.clipboard.readText()") == "value"
        page.keyboard.insert_text("count")
        expect(field).to_have_value(lf.replace("value", "count"))
        page.keyboard.press("Control+z")
        expect(field).to_have_value(lf)
        page.keyboard.press("Control+Shift+z")
        expect(field).to_have_value(lf.replace("value", "count"))
        save = page.get_by_role("button", name="저장", exact=True)
        save.click()
        expect(save).to_be_disabled()
        assert attempts[-1] == {"content": SOURCE.replace("value", "count"), "revision": "initial"}
        expect(mirror.locator('[data-syntax="string"]')).to_have_text('"<&>"')

        revision = "outside-change"
        field.press("End")
        page.keyboard.insert_text(" ")
        save.click()
        expect(page.get_by_role("alert").filter(has_text="파일을 수정했습니다")).to_be_visible()
        expect(field).not_to_have_value(lf.replace("value", "count"))
        page.get_by_role("button", name="다시 불러오기").click()
        expect(field).to_have_value(lf.replace("value", "count"))

        for filename in ["notes.unknown", "long.ts"]:
            page.goto(f"{file_url}/{filename}")
            expect(page.locator("pre").filter(has_text="const")).to_be_visible()
            expect(page.locator("pre [data-syntax]")).to_have_count(0)
            page.get_by_role("button", name="편집", exact=True).click()
            expect(page.get_by_role("textbox", name=f"{filename} 편집")).to_be_visible()
            expect(page.locator(".source-editor pre")).to_have_count(0)

        page.goto(f"{file_url}/Dockerfile")
        expect(page.locator('pre [data-syntax="keyword"]')).to_have_text("FROM")

        page.goto(f"{WEB}/development/{SESSION}/changes")
        diff = page.get_by_label("코드 diff")
        rows = diff.locator(".review-diff-row")
        for line, text, tone in [(2, "- * old", "comment"), (3, "+ * new", "comment"), (5, " const value = 12;", "keyword")]:
            code = rows.nth(line).locator("code")
            expect(code.locator(f'[data-syntax="{tone}"]')).to_be_visible()
            assert code.text_content() == text
        expect(rows.filter(has_text="- * old")).to_have_class(re.compile("bg-rose"))
        expect(rows.filter(has_text="+ * new")).to_have_class(re.compile("bg-emerald"))
        diff.get_by_role("button", name="변경 후 2줄에 메모").click()
        expect(page.get_by_text("검토 메모 · 2줄")).to_be_visible()
        assert not errors, errors


if __name__ == "__main__":
    test_syntax_highlighting()
    print("PASS syntax colors, raw chat copy and selection, native edits and CRLF save, fallback, and diff context")
