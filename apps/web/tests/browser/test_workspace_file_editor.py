"""Exercise real file and chat routes. Mock transport only, with a held PUT response."""

import base64
import json
import os
import re
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

WEB = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3211")
WORKSPACE = "file-editor-a"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jLmQAAAAASUVORK5CYII=")


def test_workspace_file_editor():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        page = browser.new_page(viewport={"width": 1150, "height": 850}, reduced_motion="reduce")
        disk = {"example.ts": ("const disk = 1;", "r1"), "README.md": ("# Markdown preview", "md")}
        attempts, pending, sent, errors = [], [], [], []
        fail_read = fail_write = False
        page.on("pageerror", lambda error: errors.append(str(error)))

        def api(route):
            url = urlsplit(route.request.url)
            path = url.path
            query = parse_qs(url.query)
            if path.endswith("/files/preview") and query["path"] == ["icon.png"]:
                route.fulfill(content_type="image/png", body=PNG)
            elif path.endswith("/files/preview"):
                route.fulfill(status=200, content_type="application/pdf", body=b"%PDF-1.7\n%%EOF\n",
                              headers={"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff"})
            elif route.request.is_navigation_request():
                route.continue_()
            elif path.endswith("/files/content"):
                name = query["path"][0]
                if name == "binary.dat":
                    route.fulfill(status=415, json={"detail": "binary file cannot be edited"})
                elif path.startswith("/workspaces/file-editor-b/"):
                    route.fulfill(json={"content": "const otherWorkspace = 1;", "revision": "other"})
                elif route.request.method == "PUT":
                    body = route.request.post_data_json
                    attempts.append(body)
                    if body["revision"] != disk[name][1]:
                        route.fulfill(status=409, json={"detail": "file changed"})
                    elif len(attempts) == 1:
                        pending.append(route)
                    elif fail_write:
                        route.fulfill(status=503, json={"detail": "fixture write failed"})
                    else:
                        disk[name] = body["content"], f"saved-{len(attempts)}"
                        route.fulfill(json={"revision": disk[name][1]})
                elif fail_read:
                    route.fulfill(status=503, json={"detail": "fixture read failed"})
                else:
                    content, revision = disk[name]
                    route.fulfill(json={"content": content, "revision": revision})
            elif path.endswith("/turns"):
                route.fulfill(json={"turns": []})
            elif path.endswith("/models"):
                route.fulfill(json={"agents": ["codex"], "tiers": ["Medium"],
                                    "lead": [{"tier": "Medium", "agent": "codex"}]})
            else:
                route.fulfill(json={"workspaces": [], "tasks": [], "requests": [], "agents": {}})

        def chat(socket):
            def receive(frame):
                payload = json.loads(frame)
                sent.append(payload["prompt"])
                socket.send(json.dumps({"type": "prompt_ack", "client_id": payload["client_id"], "accepted": True}))
            socket.on_message(receive)

        page.route(re.compile(r"/(?:threads|workspaces|settings|development|models|usage|agents)(/|\?|$)"), api)
        page.route_web_socket(re.compile(r"/ws/chat\?workspace="), chat)
        files = f"{WEB}/files/{WORKSPACE}"
        code = page.get_by_role("textbox", name="example.ts 편집")
        line = code.locator(".cm-line").first
        save = page.get_by_role("button", name="저장", exact=True)
        local = 'const local = "quoted";'
        later = 'const draftDuringSave = 2;'
        code_tab = page.locator('[data-slot="tab"]').filter(has=page.get_by_role("link", name="example.ts", exact=True))
        dirty_close = code_tab.get_by_role("button", name=re.compile("미저장 초안 유지"))
        dot = code_tab.locator('[data-slot="unsaved-dot"]')

        page.goto(f"{files}/example.ts")
        expect(code.locator('[data-syntax="keyword"]')).to_have_text("const")
        expect(page.get_by_role("button", name="미리보기", exact=True)).to_have_count(0)
        expect(save).to_be_disabled()
        code.fill(local)
        page.mouse.move(10, 300)
        expect(dot).to_be_visible()
        dirty_close.focus()
        expect(dot).to_be_hidden()
        expect(dirty_close.locator("svg")).to_be_visible()
        dirty_close.press("Enter")
        assert not attempts
        page.goto(f"{files}/example.ts")
        expect(line).to_have_text(local)

        page.goto(f"{files}/README.md")
        expect(page.get_by_role("heading", name="Markdown preview")).to_be_visible()
        page.get_by_role("button", name="편집", exact=True).click()
        md = page.get_by_role("textbox", name="README.md 편집")
        md.fill("# Unsaved Markdown")
        page.get_by_role("button", name="미리보기", exact=True).click()
        expect(page.get_by_role("heading", name="Unsaved Markdown")).to_be_visible()
        page.get_by_role("heading", name="Unsaved Markdown").press("Control+s")
        assert not attempts
        code_tab.get_by_role("link").click()
        expect(line).to_have_text(local)

        # Neither switching workspaces nor reopening the same pathname in a
        # different workspace should write or inherit the first workspace's draft.
        page.goto(f"{WEB}/files/file-editor-b/example.ts")
        expect(line).to_have_text("const otherWorkspace = 1;")
        page.goto(f"{files}/example.ts")
        expect(line).to_have_text(local)
        assert not attempts

        code.press("Control+s")
        expect(page.get_by_role("button", name="저장 중…")).to_be_disabled()
        assert len(pending) == 1 and attempts == [{"content": local, "revision": "r1"}]
        code.fill(later)
        code.press("Control+s")
        assert len(attempts) == 1
        page.get_by_role("link", name="README.md", exact=True).click()
        expect(page.get_by_role("heading", name="Unsaved Markdown")).to_be_visible()
        code_tab.get_by_role("link").click()
        expect(line).to_have_text(later)
        disk["example.ts"] = local, "r2"
        pending.pop().fulfill(json={"revision": "r2"})
        expect(save).to_be_enabled()
        expect(line).to_have_text(later)
        assert len(attempts) == 1
        fail_write = True
        save.click()
        expect(page.get_by_role("alert").filter(has_text="fixture write failed")).to_be_visible()
        expect(line).to_have_text(later)
        assert disk["example.ts"] == (local, "r2")
        fail_write = False
        save.click()
        expect(save).to_be_disabled()
        assert attempts[-1] == {"content": later, "revision": "r2"}
        expect(dot).to_have_count(0)

        external = "const ai = 3;"
        stale_local = "const myNextEdit = 4;"
        original_revision = disk["example.ts"][1]
        disk["example.ts"] = external, "external-r3"
        code.fill(stale_local)
        code.press("Meta+s")
        dialog = page.get_by_role("dialog", name="파일 저장 충돌")
        expect(dialog).to_be_visible()
        assert attempts[-1] == {"content": stale_local, "revision": original_revision}
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(line).to_have_text(stale_local)
        assert disk["example.ts"] == (external, "external-r3")

        conflict = page.get_by_role("button", name="저장 충돌 해결")
        conflict.click()
        fail_read = True
        discard = page.get_by_role("button", name="초안 폐기 후 최신 파일 불러오기")
        discard.click()
        expect(dialog.get_by_role("alert")).to_have_text("fixture read failed")
        page.keyboard.press("Escape")
        expect(line).to_have_text(stale_local)
        fail_read = False

        conflict.click()
        page.get_by_role("button", name="AI 해결 요청 작성").click()
        composer = page.get_by_role("textbox", name="메시지 입력")
        expect(composer).to_have_value(re.compile("병합한 전체 파일 내용"))
        assert not sent
        request = composer.input_value()
        versions = json.loads(request.split("\n> ")[1])
        assert versions == {"path": "example.ts", "base": later, "local": stale_local, "latest": external}
        page.get_by_role("button", name="메시지 보내기").click()
        expect(composer).to_have_value("")
        assert sent == [request]
        assert disk["example.ts"] == (external, "external-r3")

        code_tab.get_by_role("link").click()
        expect(line).to_have_text(stale_local)
        conflict.click()
        page.get_by_role("button", name="병합본 검토", exact=True).click()
        expect(page.get_by_role("region", name="최신 파일")).to_have_text(re.compile(re.escape(external)))
        merged = "const merged = 7;"
        page.get_by_role("textbox", name="병합본 편집").fill(merged)
        page.get_by_role("button", name="병합본을 초안에 적용").click()
        expect(line).to_have_text(merged)
        assert disk["example.ts"] == (external, "external-r3")
        # Another AI/disk write after review must still be rejected by Save.
        disk["example.ts"] = "const newer = 8;", "external-r4"
        save.click()
        expect(dialog).to_be_visible()
        assert attempts[-1] == {"content": merged, "revision": "external-r3"}
        discard.click()
        expect(dialog).to_be_hidden()
        expect(line).to_have_text("const newer = 8;")
        expect(dot).to_have_count(0)
        assert disk["example.ts"][1] == "external-r4"

        # Split panes use a real same-origin iframe. The shell must see a
        # draft authored there and the file must survive closing that pane.
        page.get_by_role("button", name="현재 탭 오른쪽에 분할").click()
        frame = page.frame_locator('iframe[data-slot="pane-frame"][src*="/example.ts"]')
        split_editor = frame.get_by_role("textbox", name="example.ts 편집")
        split_editor.fill("const editedInPane = 9;")
        expect(dirty_close).to_be_visible()
        dirty_close.click()
        assert disk["example.ts"] == ("const newer = 8;", "external-r4")
        page.goto(f"{files}/example.ts")
        expect(line).to_have_text("const editedInPane = 9;")

        page.goto(f"{files}/binary.dat")
        expect(page.get_by_role("alert").filter(has_text="바이너리 파일")).to_be_visible()
        expect(page.get_by_role("textbox", name="binary.dat 편집")).to_have_count(0)
        image_page = page.goto(f"{files}/icon.png")
        assert image_page.status == 200
        image = page.get_by_role("img", name="icon.png")
        expect(image).to_have_js_property("naturalWidth", 1)
        expect(page.get_by_role("textbox", name="icon.png 편집")).to_have_count(0)
        with page.expect_response(lambda res: "/files/preview?path=paper.pdf" in res.url) as response:
            pdf_page = page.goto(f"{files}/paper.pdf")
        assert pdf_page.status == 200
        expect(page.locator('iframe[title="paper.pdf PDF 미리보기"]')).to_be_visible()
        assert response.value.headers["content-type"] == "application/pdf"
        assert response.value.headers["content-disposition"] == "inline"
        expect(page.get_by_role("textbox", name="paper.pdf 편집")).to_have_count(0)
        assert not errors, errors


def test_workspace_file_editor_mixed_endings():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("ANA_TEST_CHROMIUM"))
        page = browser.new_page()
        original = "const disk = 1;\r\n// second\n// third"
        attempts = []

        def api(route):
            if route.request.is_navigation_request():
                route.continue_()
            elif urlsplit(route.request.url).path.endswith("/files/content"):
                if route.request.method == "PUT":
                    attempts.append(route.request.post_data_json)
                    route.fulfill(json={"revision": "r2"})
                else:
                    route.fulfill(json={"content": original, "revision": "r1"})
            else:
                route.fulfill(json={"workspaces": [], "tasks": [], "requests": [], "agents": {}})

        page.route(re.compile(r"/(?:workspaces|settings|development|models|usage|agents)(/|\?|$)"), api)
        href = f"/files/{WORKSPACE}/example.ts"
        page.goto(f"{WEB}{href}")
        code = page.get_by_role("textbox", name="example.ts 편집")
        lines = code.locator(".cm-line")
        save = page.get_by_role("button", name="저장", exact=True)
        dot = page.locator('[data-slot="unsaved-dot"]')
        draft_key = f"ana:file-draft-v2:{href}"
        expect(lines).to_have_text(original.splitlines())
        code.press("Control+Home")
        code.press("End")
        code.press("Delete")
        expect(save).to_be_enabled()
        expect(dot).to_be_visible()
        code.press("Control+z")
        expect(lines).to_have_text(original.splitlines())
        expect(save).to_be_disabled()
        expect(dot).to_have_count(0)
        assert page.evaluate("key => sessionStorage.getItem(key)", draft_key) is None
        code.press("Control+y")
        expect(lines).to_have_text(["const disk = 1;// second", "// third"])
        expect(save).to_be_enabled()
        code.press("Control+z")

        # Redo an inserted CRLF, then remove both CRLFs in one history entry.
        code.press("Control+Home")
        code.press("End")
        code.press("Enter")
        code.press("Control+z")
        expect(save).to_be_disabled()
        code.press("Control+y")
        with_blank = ["const disk = 1;", "", "// second", "// third"]
        expect(lines).to_have_text(with_blank)
        code.press("Control+Home")
        code.press("End")
        page.keyboard.press("Delete")
        page.keyboard.press("Delete")
        expect(lines).to_have_text(["const disk = 1;// second", "// third"])
        code.press("Control+z")
        expect(lines).to_have_text(with_blank)
        code.press("Control+y")
        expect(lines).to_have_text(["const disk = 1;// second", "// third"])
        code.press("Control+z")

        code.press("Control+End")
        page.keyboard.insert_text(" edited")
        expect(save).to_be_enabled()
        assert attempts == []
        code.press("Control+s")
        expect(save).to_be_disabled()
        assert attempts == [{"content": "const disk = 1;\r\n\r\n// second\n// third edited", "revision": "r1"}]


if __name__ == "__main__":
    test_workspace_file_editor()
    test_workspace_file_editor_mixed_endings()
    print("PASS file modes, dirty tabs, manual and delayed saves, 409, reviewed AI request, explicit discard, and mixed line endings")
