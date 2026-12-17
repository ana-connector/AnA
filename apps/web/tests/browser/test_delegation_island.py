"""The delegation island: one pill at the top of a conversation for delegated work.

Driven from the development-only /ui-harness/delegation page, which feeds the
same buildDelegation() the chat page uses. The inline "완료 0/1" card must be
gone from the transcript, so that string is also checked in the page source.
"""

import os
import sys

from playwright.sync_api import sync_playwright

BASE = os.environ.get("ANA_E2E_WEB", "http://127.0.0.1:3211")
URL = f"{BASE}/ui-harness/delegation"
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))


ISLAND = "[data-slot=delegation-island]"
PILL = f"{ISLAND} > div > button"

BOX = """() => {
  const r = document.querySelector('[data-slot=delegation-island] > div').getBoundingClientRect();
  const c = document.getElementById('composer').getBoundingClientRect();
  return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, width: r.width,
           composerTop: c.top, vw: innerWidth, overflow: document.documentElement.scrollWidth > innerWidth };
}"""


def scene(page, name):
    page.click(f"#scene-{name}")
    page.wait_for_timeout(150)


def run(browser, **context):
    ctx = browser.new_context(**({"viewport": {"width": 1100, "height": 800}} | context))
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    # The harness uses local fixtures; isolate app-shell requests from production.
    page.route("http://127.0.0.1:8100/**", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body='{"workspaces": [], "threads": [], "requests": [], "agents": [], "tasks": []}'))
    page.goto(URL, wait_until="networkidle")
    return ctx, page, errors


with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM") or None)
    ctx, page, errors = run(browser)

    # --- zero -----------------------------------------------------------
    scene(page, "zero")
    check("nothing is drawn without delegated work", page.locator(ISLAND).count() == 0)

    # --- one running ------------------------------------------------------
    scene(page, "one")
    pill = page.locator(PILL)
    check("one running task shows only the count", pill.locator(".status-mark__label").inner_text().strip() == "1", pill.inner_text())
    check("the pill announces the running count", pill.get_attribute("aria-label") == "실행 중인 위임 작업 1개")
    check("the collapsed pill has a spinner", page.locator(f'{PILL} .status-mark[data-status="running"]').count() == 1)
    collapsed = page.evaluate(BOX)
    check("it sits at the top, clear of the composer", collapsed["top"] >= 0 and collapsed["bottom"] < collapsed["composerTop"])
    check("the relay card is not reachable while collapsed", page.get_by_role("radiogroup").count() == 0
          or not page.get_by_role("radiogroup").is_visible())

    # --- hover expands and shows the relay --------------------------------
    pill.hover()
    samples = page.evaluate("""async () => {
      const samples = [];
      const root = document.querySelector('[data-slot=delegation-island] > div');
      const card = document.querySelector('.agent-relay');
      const start = performance.now();
      while (performance.now() - start < 320) {
        samples.push({width: root.getBoundingClientRect().width, card: card.getBoundingClientRect().width});
        await new Promise(requestAnimationFrame);
      }
      return samples;
    }""")
    check("expanding never reflows the relay diagram", max(s["card"] for s in samples) - min(s["card"] for s in samples) < 1)
    check("expansion does not bounce or restart", all(b["width"] >= a["width"] - 1 for a, b in zip(samples, samples[1:])))
    page.wait_for_selector("[role=radiogroup]", state="visible", timeout=3000)
    page.wait_for_timeout(450)
    wide = page.evaluate(BOX)
    check("Status Mark uses an animated progress arc", page.locator(f"{PILL} .status-mark__ring").get_attribute("stroke-dasharray") is not None)
    check("hover widens the island", wide["width"] > collapsed["width"] + 100, f"{collapsed['width']} -> {wide['width']}")
    check("hover shows the Agent Relay radiogroup", page.get_by_role("radiogroup", name="위임 작업").is_visible())
    check("the hub label is Korean", "위임" in page.locator(".agent-relay__label").inner_text())
    option = page.get_by_role("radio").first
    check("the task is a radio with its Korean status", "실행 중" in option.inner_text() and "브랜치 이름 규칙 적용" in option.inner_text(),
          option.inner_text())
    check("the branch is on the card", "feat/a" in option.inner_text())
    page.mouse.move(700, 500)
    page.wait_for_timeout(500)
    check("leaving collapses it again", not page.get_by_role("radiogroup").is_visible())

    # --- activating a task opens it ---------------------------------------
    pill.hover()
    page.wait_for_selector("[role=radiogroup]", state="visible")
    page.wait_for_timeout(400)
    page.get_by_role("radio").first.click()
    check("choosing a task opens its view", page.locator("#opened").inner_text() == "a", page.locator("#opened").inner_text())

    # --- keyboard ---------------------------------------------------------
    scene(page, "many")
    page.mouse.move(700, 500)
    pill = page.locator(PILL)
    check("many: the collapsed count is the running tasks only", pill.locator(".status-mark__label").inner_text().strip() == "3", pill.inner_text())
    for _ in range(12):
        page.keyboard.press("Tab")
        if page.evaluate("() => document.activeElement?.matches('[data-slot=delegation-island] > div > button')"):
            break
    focused_pill = page.evaluate("() => document.activeElement?.closest('[data-slot=delegation-island]') !== null")
    check("the pill is reachable by Tab", focused_pill)
    page.wait_for_timeout(450)
    check("keyboard focus expands it", page.get_by_role("radiogroup").is_visible())
    radios = page.get_by_role("radio")
    check("every task, running or not, is reachable", radios.count() == 5 + 1, str(radios.count()))
    texts = " | ".join(radios.all_inner_texts())
    for label in ("실패", "완료", "병합 대기"):
        check(f"status '{label}' is spelled out", label in texts, texts)
    page.keyboard.press("Tab")
    checked_before = page.get_by_role("radio", checked=True).inner_text()
    page.keyboard.press("ArrowDown")
    check("arrow keys move the relay selection", page.get_by_role("radio", checked=True).inner_text() != checked_before)
    page.keyboard.press("End")
    check("End selects the last task", page.get_by_role("radio").last.get_attribute("aria-checked") == "true")
    page.keyboard.press("Home")
    check("Home selects the first task", page.get_by_role("radio").first.get_attribute("aria-checked") == "true")
    page.keyboard.press("Escape")
    page.wait_for_timeout(450)
    check("Escape closes it and returns focus to the pill",
          not page.get_by_role("radiogroup").is_visible()
          and page.evaluate("() => document.activeElement?.getAttribute('aria-expanded') === 'false'"))

    check("removed and merged branches never appear in the relay",
          page.get_by_role("radio", include_hidden=True).count() == 6 and page.get_by_text("삭제된 과거 실행 작업").count() == 0
          and page.get_by_text("삭제된 과거 실패").count() == 0 and page.get_by_text("병합 완료 브랜치").count() == 0)

    # --- long names stay inside the island ---------------------------------
    pill = page.locator(PILL)
    pill.hover()
    page.wait_for_timeout(500)
    inside = page.evaluate("""() => {
      const box = document.querySelector('[data-slot=delegation-island] > div').getBoundingClientRect();
      return [...document.querySelectorAll('.agent-relay__option')]
        .every(o => { const r = o.getBoundingClientRect(); return r.left >= box.left - 1 && r.right <= box.right + 1; });
    }""")
    check("long task names do not push rows out of the island", inside)
    check("the expanded island stays above the composer", page.evaluate(BOX)["bottom"] <= page.evaluate(BOX)["composerTop"])

    # --- settled work leaves -------------------------------------------------
    scene(page, "settled")
    page.mouse.move(700, 500)
    check("finished and merged branches remove the island entirely", page.locator(ISLAND).count() == 0)

    # --- the transcript no longer carries its own card ----------------------
    page.goto(f"{BASE}/ui-harness", wait_until="networkidle")
    check("no inline '완료 0/1' summary on the transcript harness", page.locator("text=완료 0/1").count() == 0)
    ctx.close()

    # --- touch: tap pins it open --------------------------------------------
    ctx, page, touch_errors = run(browser, has_touch=True, viewport={"width": 390, "height": 760})
    page.click("#scene-many")
    page.locator(PILL).tap()
    page.wait_for_selector("[role=radiogroup]", state="visible", timeout=3000)
    page.wait_for_timeout(450)
    box = page.evaluate(BOX)
    check("touch: a tap expands it", page.get_by_role("radiogroup").is_visible())
    check("touch: it fits a 390px screen", box["left"] >= 0 and box["right"] <= box["vw"] and not box["overflow"], str(box))
    check("touch: targets are at least 40px tall", page.locator(PILL).bounding_box()["height"] >= 40)
    page.mouse.click(190, 700)
    page.wait_for_timeout(450)
    check("touch: tapping outside closes it", not page.get_by_role("radiogroup").is_visible())
    ctx.close()

    # --- dark and reduced motion --------------------------------------------
    ctx, page, dark_errors = run(browser, color_scheme="dark", reduced_motion="reduce")
    page.evaluate("document.documentElement.classList.add('dark')")
    page.click("#scene-many")
    page.locator(PILL).hover()
    page.wait_for_selector("[role=radiogroup]", state="visible")
    page.wait_for_timeout(100)
    check("reduced motion: the spinner does not spin",
          page.evaluate("() => getComputedStyle(document.querySelector('[data-slot=delegation-island] svg')).animationName") == "none")
    card = page.evaluate("() => getComputedStyle(document.querySelector('.agent-relay')).getPropertyValue('--ar-card').trim()")
    check("dark theme resolves the relay card color", card != "", card)
    bg = page.evaluate("() => getComputedStyle(document.querySelector('.agent-relay__option')).backgroundColor")
    check("dark card is dark", page.evaluate("""() => { const c = document.createElement('canvas').getContext('2d'); c.fillStyle = getComputedStyle(document.querySelector('.agent-relay__option')).backgroundColor; c.fillRect(0,0,1,1); return [...c.getImageData(0,0,1,1).data].slice(0,3).reduce((a,b)=>a+b,0) < 200; }"""), bg)
    ctx.close()
    browser.close()

for name, ok, detail in results:
    print(("PASS" if ok else "FAIL"), name, "" if ok else f"-- {detail}")
all_errors = errors + touch_errors + dark_errors
check("no console or page errors", not all_errors, "; ".join(all_errors)[:300])
print(("PASS" if results[-1][1] else "FAIL"), results[-1][0], "" if results[-1][1] else f"-- {results[-1][2]}")
sys.exit(0 if all(ok for _, ok, _ in results) else 1)
