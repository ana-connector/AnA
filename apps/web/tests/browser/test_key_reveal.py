"""Independent, preloaded secret values using the original Key Reveal component."""
import os
from playwright.sync_api import sync_playwright, expect

BASE=os.environ.get('ANA_E2E_WEB','http://127.0.0.1:3211')
values={'FIRST_KEY':'fixture_first_123456','SECOND_KEY':'fixture_second_654321'}
with sync_playwright() as p:
    browser=p.chromium.launch()
    context=browser.new_context(permissions=['clipboard-read','clipboard-write'],viewport={'width':1280,'height':900})
    page=context.new_page()
    errors=[]
    page.on('pageerror',lambda error:errors.append(str(error)))
    page.route('**/workspaces',lambda route:route.fulfill(json={'workspaces':[]}))
    page.route('**/secrets',lambda route:route.continue_() if route.request.resource_type=='document' else route.fulfill(json={'key_persistent':True,'secrets':[{'scope':'global','name':name,'updated_at':'2026-12-17T00:00:00Z'} for name in values]}))
    loaded=[]
    def reveal(route):
        name=route.request.url.split('/')[-2]
        loaded.append(name)
        route.fulfill(json={'value':values[name]})
    page.route('**/secrets/*/*/reveal',reveal)
    page.goto(BASE+'/secrets',wait_until='networkidle')
    expect(page.locator('.key-reveal')).to_have_count(2)
    assert set(loaded)==set(values)
    assert page.get_by_role('button',name='값 불러오기').count()==0
    for index,name in enumerate(values):
        key=page.locator('.key-reveal').nth(index)
        control=key.locator('button').first
        expect(control).to_be_enabled()
        expect(control).to_have_attribute('aria-pressed','false')
        control.hover()
        page.mouse.down()
        expect(control).to_have_attribute('aria-pressed','true')
        expect(key.locator('.key-reveal__sr')).to_have_text(name+': '+values[name])
        page.mouse.up()
        expect(control).to_have_attribute('aria-pressed','false')
        expect(page.locator('.key-reveal').nth(1-index).locator('button').first).to_be_enabled()
    first=page.locator('.key-reveal').first.locator('button').first
    first.focus()
    page.keyboard.down('Space')
    expect(first).to_have_attribute('aria-pressed','true')
    page.keyboard.up('Space')
    expect(first).to_have_attribute('aria-pressed','false')
    first.hover()
    page.mouse.down()
    expect(first).to_have_attribute('aria-pressed','true')
    page.evaluate("window.dispatchEvent(new Event('blur'))")
    expect(first).to_have_attribute('aria-pressed','false')
    page.mouse.up()
    page.get_by_role('button',name='Copy SECOND_KEY',exact=True).click()
    assert page.evaluate('navigator.clipboard.readText()')==values['SECOND_KEY']
    storage=page.evaluate('JSON.stringify({...localStorage,...sessionStorage})')
    assert not any(value in storage for value in values.values())
    assert not errors,errors
    browser.close()
print('PASS secret values preload without a button, independent reveal controls, pointer/keyboard hold, blur hide, clipboard copy and no browser-storage persistence')
