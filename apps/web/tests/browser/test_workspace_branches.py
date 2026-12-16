"""Workspace navigation, branch creation, and Git on the disposable browser stack."""

import os
import time

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3211")
API = os.environ.get("ANA_E2E_API", "http://127.0.0.1:8123")
name = f"branch-flow-{time.time_ns()}"

with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    created = page.request.post(f"{API}/workspaces", data={"name": name})
    assert created.ok, created.text()
    project = created.json()
    project_url = f"{BASE}/{project['id']}"
    sockets = []
    errors = []
    page.on("websocket", lambda socket: sockets.append(socket.url) if "/ws/chat" in socket.url else None)
    page.on("pageerror", lambda error: errors.append(str(error)))

    page.goto(project_url, wait_until="networkidle")
    sidebar = page.locator('[data-sidebar="sidebar"]')
    expect(sidebar.get_by_role("button", name=name, exact=True)).to_be_visible()
    expect(page.locator('[data-slot="pane-frame"]')).to_have_count(0)
    assert len(sockets) == 1, sockets
    expect(sidebar.get_by_label("작업 이름")).to_have_count(0)

    # Branch creation stays accessible with the explorer closed.
    page.get_by_role("button", name="프로젝트 탐색기 닫기").click()
    page.get_by_role("button", name="브랜치 추가").click()
    dialog = page.get_by_role("dialog", name="브랜치 추가")
    dialog.get_by_label("작업 이름").fill("First task")
    dialog.get_by_label("Git 브랜치명").fill("feat/first-task")
    with page.expect_response(lambda response: response.url.endswith("/branches") and response.request.method == "POST") as pending_branch:
        dialog.get_by_role("button", name="만들고 열기").click()
    result = pending_branch.value
    assert result.ok, result.text()
    branch = result.json()
    branch_url = f"{BASE}/{branch['id']}"
    page.wait_for_url(branch_url, timeout=15000)
    branch_row = sidebar.get_by_role("button", name="First task", exact=True)
    expect(branch_row).to_have_attribute("aria-current", "page")
    expect(page.get_by_role("dialog", name="브랜치 추가")).to_have_count(0)
    composer = page.get_by_role("textbox", name="메시지 입력")
    composer.fill("draft for the first task")

    page.get_by_role("button", name="브랜치 추가").click()
    dialog.get_by_label("작업 이름").fill("Duplicate task")
    dialog.get_by_label("Git 브랜치명").fill("feat/first-task")
    dialog.get_by_role("button", name="만들고 열기").click()
    expect(dialog.get_by_role("alert")).to_be_visible()
    expect(dialog.get_by_label("작업 이름")).to_have_value("Duplicate task")
    dialog.get_by_role("button", name="취소").click()

    page.get_by_role("button", name="프로젝트 탐색기 열기").click()
    page.get_by_role("tab", name="Git 이력").click()
    graph = page.get_by_role("list", name="최근 커밋")
    expect(graph.get_by_text("feat/first-task", exact=True)).to_be_visible()
    expect(graph.get_by_text("main", exact=True)).to_be_visible()
    page.get_by_role("link", name="설정", exact=True).click()
    page.wait_for_url(f"{BASE}/settings")
    expect(graph).to_be_visible()
    expect(branch_row).to_have_attribute("aria-current", "page")
    page.go_back()
    page.wait_for_url(branch_url)
    page.reload(wait_until="networkidle")
    expect(branch_row).to_have_attribute("aria-current", "page")

    sidebar.get_by_role("button", name=name, exact=True).click()
    page.wait_for_url(project_url)
    expect(composer).to_have_value("")
    composer.fill("draft for the project")
    branch_row.click()
    page.wait_for_url(branch_url)
    expect(composer).to_have_value("draft for the first task")
    expect(page.locator('[data-slot="pane-frame"]')).to_have_count(0)

    page.set_viewport_size({"width": 390, "height": 844})
    page.locator('[data-sidebar="trigger"]').click()
    expect(branch_row).to_be_visible()
    branch_row.click()
    page.get_by_role("button", name="프로젝트 탐색기 열기").click()
    expect(page.get_by_role("dialog", name="프로젝트 탐색기")).to_be_visible()
    expect(page.get_by_role("tab", name="파일", exact=True)).to_be_visible()
    expect(page.get_by_role("tab", name="Git 이력")).to_be_visible()
    assert not errors, errors
    browser.close()

print("PASS workspace navigation, single socket, branch creation and errors, Git refs, reload, mobile")
