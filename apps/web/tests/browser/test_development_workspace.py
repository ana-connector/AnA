"""Review, resume, search, terminals and independent chat in a disposable stack.

Use scripts/e2e-stack.sh or pass ANA_E2E_WEB, ANA_E2E_API, and an isolated
ANA_E2E_TERMINAL_KEY. It deliberately creates and edits fixture repositories.
"""
import os
import time

from playwright.sync_api import expect, sync_playwright

WEB = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3211")
API = os.environ.get("ANA_E2E_API", "http://127.0.0.1:8123")
KEY = os.environ.get("ANA_E2E_TERMINAL_KEY", "e2e-terminal")
STAMP = time.time_ns()


def ok(response):
    assert response.ok, f"{response.url} {response.status}: {response.text()[:500]}"
    return response.json()


with sync_playwright() as p:
    browser = p.chromium.launch()
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page_errors = []
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    project = ok(page.request.post(f"{API}/workspaces", data={"name": f"Review fixture {STAMP}"}))
    other = ok(page.request.post(f"{API}/workspaces", data={"name": f"Other fixture {STAMP}"}))

    def dev(workspace, suffix=""):
        return f"{API}/workspaces/{workspace['id']}/development{suffix}"

    def run(workspace, command):
        headers = {"x-ana-workspace-key": KEY}
        commands = ok(page.request.get(dev(workspace)))["settings"].get("commands", [])
        commands = [entry for entry in commands if entry["name"] != "Fixture"]
        commands.append({"name": "Fixture", "command": command})
        ok(page.request.patch(dev(workspace), headers=headers, data={"commands": commands}))
        result = ok(page.request.post(dev(workspace, "/process"), headers=headers,
                                      data={"name": "Fixture", "action": "start"}))
        for _ in range(50):
            if not result["running"]:
                break
            page.wait_for_timeout(100)
            result = ok(page.request.post(dev(workspace, "/process"), headers=headers,
                                          data={"name": "Fixture", "action": "logs"}))
        assert result["exit_code"] == 0, result
        return result.get("log", "")

    run(project, f"""printf 'before\n' > example.txt
        git init --bare /tmp/ana-review-origin-{STAMP}
        git remote add origin /tmp/ana-review-origin-{STAMP}
    """)
    ok(page.request.post(dev(project, "/git"), data={"action": "stage", "path": "example.txt"}))
    first = ok(page.request.post(dev(project, "/git"), data={"action": "commit", "message": "Seed review"}))
    refs = ok(page.request.get(dev(project, "/refs")))
    assert any(ref["name"] == "main" for ref in refs["refs"]), refs
    branch = ok(page.request.post(f"{API}/workspaces/{project['id']}/branches", data={
        "name": "Review branch", "branch": f"review-{STAMP}", "start_ref": first["commit"],
    }))
    run(branch, "printf 'after\n' > example.txt")
    patch = ok(page.request.get(dev(branch, "/diff"), params={"path": "example.txt"}))
    assert "-before" in patch["patch"] and "+after" in patch["patch"]

    branch_url = f"{WEB}/{branch['id']}"
    page.goto(branch_url, wait_until="networkidle")
    chat = page.get_by_role("textbox", name="메시지 입력")
    chat.fill("draft retained across workspaces")
    page.get_by_role("button", name="작업 공간 도구").click()
    changes_url = f"{WEB}/development/{branch['id']}/changes"
    page.wait_for_url(changes_url)
    expect(page.get_by_text("+after", exact=True)).to_be_visible()
    page.get_by_role("button", name="변경 후 1줄에 메모").click()
    page.get_by_role("textbox", name="검토 메모").fill("Check the new line.")
    page.get_by_role("button", name="메모 저장").click()
    expect(page.get_by_role("textbox", name="검토 메모")).to_have_value("")
    page.get_by_role("button", name="example.txt 스테이징", exact=True).click()
    page.get_by_role("textbox", name="커밋 메시지").fill("Review change")
    page.get_by_role("button", name="커밋", exact=True).click()
    expect(page.get_by_text("표시할 변경 사항이 없습니다.")).to_be_visible()
    page.get_by_role("button", name="기준 브랜치 대비").click()
    expect(page.get_by_text("+after", exact=True)).to_be_visible()

    page.get_by_role("button", name=other["name"], exact=True).click()
    page.wait_for_url(f"{WEB}/{other['id']}")
    root = page.get_by_role("button", name=project["name"], exact=True)
    root.locator("..").get_by_role("button", name=f"{project['name']} 브랜치").click()
    page.get_by_role("button", name="Review branch", exact=True).click()
    page.wait_for_url(changes_url)
    page.reload(wait_until="networkidle")
    expect(page.get_by_role("navigation", name="작업 공간 도구")).to_be_visible()

    page.keyboard.press("Control+k")
    search = page.get_by_placeholder("작업 공간, 탭 또는 파일")
    search.fill("example.txt")
    page.get_by_role("option", name="example.txt", exact=True).click()
    page.wait_for_url(f"{WEB}/files/{branch['id']}/example.txt")
    page.get_by_role("button", name="작업 공간 대화", exact=True).click()
    dialog = page.get_by_role("dialog", name="작업 공간 대화")
    dialog.get_by_role("textbox", name="새 대화 이름").fill("Independent review")
    dialog.get_by_role("button", name="대화 만들기").click()
    page.wait_for_url(f"{WEB}/chat-*")
    conversation = next(item for item in ok(page.request.get(f"{API}/workspaces"))["workspaces"]
                        if item["name"] == "Independent review" and item["conversation_of"] == branch["id"])
    assert conversation["path"] == branch["path"]
    expect(chat).to_have_value("")
    page.get_by_role("button", name="작업 공간 도구").click()
    page.wait_for_url(changes_url)
    page.get_by_role("button", name="기준 브랜치 대비").click()
    expect(page.get_by_text("+after", exact=True)).to_be_visible()
    page.get_by_role("textbox", name="검토 메모").fill("Keep this in the independent review chat.")
    page.get_by_role("button", name="대화에 첨부").click()
    page.wait_for_url(f"{WEB}/{conversation['id']}")
    expect(chat).to_have_value("코드 검토 메모\nexample.txt\n\nKeep this in the independent review chat.")
    page.get_by_role("button", name="작업 공간 대화", exact=True).click()
    dialog.get_by_role("button", name="기본 대화").click()
    page.wait_for_url(branch_url)
    expect(chat).to_have_value("draft retained across workspaces")

    page.get_by_role("button", name="작업 공간 도구").click()
    page.get_by_role("button", name="터미널", exact=True).click()
    page.get_by_role("textbox", name="작업 공간 실행 키").fill(KEY)
    page.get_by_role("button", name="연결", exact=True).click()
    expect(page.get_by_role("status").filter(has_text="연결됨")).to_be_visible(timeout=15000)
    terminal = page.locator(".xterm-helper-textarea")
    terminal.focus()
    page.keyboard.type("printf TERM_OK > terminal-proof.txt")
    page.keyboard.press("Enter")
    for _ in range(30):
        if ok(page.request.get(dev(branch, "/search"), params={"q": "terminal-proof"}))["paths"]:
            break
        page.wait_for_timeout(100)
    else:
        raise AssertionError("The PTY did not execute the command in the worktree")

    page.keyboard.type("rm terminal-proof.txt")
    page.keyboard.press("Enter")
    for _ in range(30):
        if not ok(page.request.get(dev(branch, "/search"), params={"q": "terminal-proof"}))["paths"]:
            break
        page.wait_for_timeout(100)
    else:
        raise AssertionError("The terminal fixture file was not removed")
    new_page = context.new_page()
    new_page.goto(f"{WEB}/")
    new_page.wait_for_url(f"{WEB}/development/{branch['id']}/terminal")
    pushed = ok(page.request.post(dev(branch, "/git"), data={"action": "push"}))
    assert pushed["branch"] == branch["branch"]
    merged = ok(page.request.post(dev(branch, "/git"), data={"action": "merge"}))
    assert merged["status"] == "merged", merged
    imported = ok(page.request.post(dev(project, "/import"), data={
        "mode": "branch", "source": f"refs/heads/{branch['branch']}",
    }))
    assert imported["id"] == branch["id"], imported
    assert ok(page.request.get(dev(project, "/search"), params={"q": "example"}))["paths"] == ["example.txt"]
    assert not page_errors, page_errors

print("PASS Git diff, notes, stage/commit/push/merge, refs/import, persisted layout, search, chat and terminal")
