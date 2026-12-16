"""Workspace creation, branch access, and session switching in the real browser.

Run by scripts/e2e-stack.sh against its disposable stack; it does not touch
an existing workspace or restart the development containers.
"""
import os
import sys
import time

from playwright.sync_api import sync_playwright

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3211")
API = os.environ.get("ANA_E2E_API", "http://127.0.0.1:8123")
name = f"branch-flow-{time.time_ns()}"
checks = []


def check(label, condition):
    checks.append((label, bool(condition)))


with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    created = page.request.post(f"{API}/workspaces", data={"name": name})
    if not created.ok:
        raise RuntimeError(f"workspace creation failed: {created.status} {created.text()[:200]}")
    project = created.json()
    page.goto(f"{BASE}/{project['id']}", wait_until="networkidle")
    sidebar = page.locator('[data-sidebar="sidebar"]').first
    sidebar.get_by_text(name).wait_for()
    check("created workspace appears in left sidebar", sidebar.get_by_text(name).count() > 0)

    sidebar.get_by_label("프로젝트 브랜치").get_by_placeholder("작업 이름").fill("First task")
    sidebar.get_by_label("프로젝트 브랜치").get_by_role("button", name="만들기").click()
    sidebar.get_by_role("button", name="First task 설정").wait_for(timeout=15000)
    branch = next(item for item in page.request.get(f"{API}/workspaces").json()["workspaces"]
                  if item["parent_id"] == project["id"] and item["name"] == "First task")
    ref = branch["branch"]
    branch_row = sidebar.locator("button[title]", has_text=ref).first
    branch_row.wait_for(timeout=15000)
    check("new branch is listed on the left", bool(ref))

    branch_form = sidebar.get_by_label("프로젝트 브랜치")
    branch_form.get_by_placeholder("작업 이름").fill("Duplicate task")
    branch_form.get_by_role("textbox", name="Git 브랜치명").fill(ref)
    branch_form.get_by_role("button", name="만들기").click()
    branch_form.get_by_role("alert").wait_for(timeout=15000)
    check("failed branch creation preserves the existing branch", branch_row.is_visible())

    page.get_by_role("button", name="파일 사이드바 닫기").click()
    check("closing the right panel keeps branch access", branch_row.is_visible())
    branch_row.click()
    page.wait_for_url(f"{BASE}/*", timeout=10000)
    branch_url = page.url
    check("branch opens a separate session", branch_url != f"{BASE}/{project['id']}")
    sidebar.get_by_text(name).first.click()
    page.wait_for_url(f"{BASE}/{project['id']}", timeout=10000)
    branch_row.click()
    page.wait_for_url(branch_url, timeout=10000)
    check("switching sessions returns to the same branch", page.url == branch_url)

    page.set_viewport_size({"width": 360, "height": 740})
    page.locator('[data-sidebar="trigger"]').click()
    check("mobile left sidebar exposes branch", page.locator('[data-sidebar="sidebar"] button[title]', has_text=ref).first.is_visible())
    browser.close()

for label, passed in checks:
    print(f"{'PASS' if passed else 'FAIL'} {label}")
sys.exit(0 if all(passed for _, passed in checks) else 1)
