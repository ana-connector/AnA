import os
from playwright.sync_api import sync_playwright, expect

repo = dict(name='demo',full_name='owner/demo',clone_url='https://github.com/owner/demo.git',url='https://github.com/owner/demo',description='',private=True,default_branch='main',empty=False)
existing = dict(id='existing',name='Existing demo',path='/tmp/demo',icon='',branch='main',archived=False)
with sync_playwright() as p:
    browser = p.chromium.launch(args=['--enable-unsafe-swiftshader'])
    page = browser.new_page(viewport=dict(width=390,height=1000))
    page.set_default_timeout(12000)
    errors=[]
    page.on('pageerror',lambda e: errors.append(str(e)))
    page.route('**/github/repositories*',lambda route: route.fulfill(json=dict(connected=True,repositories=[repo],next_page=None)))
    page.route('**/github/repository?*',lambda route: route.fulfill(json={**repo,'branches':['main','feature'],'next_page':None,'existing':[existing]}))
    created=[]
    def create(route):
        created.append(route.request.post_data_json)
        route.fulfill(json=dict(id='new',name='demo',path='/tmp/new',icon=''))
    page.route('**/workspaces',lambda route: create(route) if route.request.method == 'POST' else route.fulfill(json={"workspaces": []}))
    page.goto(os.environ.get('ANA_E2E_WEB', 'http://127.0.0.1:3211') + '/ui-harness/github',wait_until='networkidle')
    page.get_by_role('tab',name='GitHub 저장소').click()
    page.get_by_role('option',name='owner/demo 비공개').click()
    expect(page.locator('#start-name')).to_have_value('demo')
    expect(page.get_by_role('button',name='기존 워크스페이스 열기')).to_be_visible()
    page.get_by_role('button',name='기존 워크스페이스 열기').click()
    expect(page.locator('#opened')).to_have_text('opened:existing')
    assert not created
    page.locator('#start-branch').click()
    page.get_by_role('option',name='feature',exact=True).click()
    page.get_by_role('button',name='만들고 열기').click()
    expect(page.locator('#opened')).to_have_text('created:new')
    assert created[0]['branch']=='feature' and created[0]['reuse_existing']
    page.locator('#start-name').fill('Custom name')
    page.locator('#start-clone').fill('https://github.com/owner/another')
    page.wait_for_timeout(650)
    expect(page.locator('#start-name')).to_have_value('Custom name')
    page.locator('#start-name').fill('')
    page.locator('#start-clone').fill('https://github.com/owner/demo')
    expect(page.locator('#start-name')).to_have_value('demo')
    expect(page.locator('.lattice-loader')).to_be_visible()
    expect(page.locator('.thought-line').first).to_be_visible()
    page.get_by_role('button',name='작업 1회',exact=False).click()
    expect(page.locator('.call-chip')).to_be_visible()
    page.locator('.call-chip').click()
    expect(page.get_by_role('dialog')).to_be_visible()
    page.keyboard.press('Escape')
    page.locator('#settle').click()
    expect(page.locator('.call-chip')).to_have_attribute('data-status','done')
    for width in (320,390,1280):
        page.set_viewport_size(dict(width=width,height=1000))
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), f'overflow {width}'
        marker = page.locator('[data-slot=marker-content]').bounding_box()
        assert marker['x'] + marker['width'] <= width
        light=page.locator('.prompt-bar__light').bounding_box()
        field=page.locator('.prompt-bar__field').bounding_box()
        assert light['height'] <= 34 and light['y'] >= field['y']+field['height']*.65
    page.set_viewport_size(dict(width=390,height=1000))
    page.locator('.prompt-bar__field').screenshot(path='/tmp/ana-prompt-fixed.png')
    assert page.locator('img[src^="data:image/svg+xml"]').evaluate('(e)=>getComputedStyle(e).borderRadius')=='0px'
    assert not errors,errors
    # Public URL imports remain available when no personal token is configured.
    page.route('**/github/repositories*',lambda route: route.fulfill(json=dict(connected=False,repositories=[],next_page=None)))
    page.reload(wait_until='networkidle')
    page.get_by_role('tab',name='GitHub 저장소').click()
    expect(page.get_by_role('textbox',name='GitHub 개인 액세스 토큰')).to_be_visible()
    page.locator('#start-clone').fill('https://github.com/owner/demo')
    expect(page.locator('#start-name')).to_have_value('demo')
    expect(page.get_by_role('button',name='기존 워크스페이스 열기')).to_be_visible()
    # Exercise the sidebar entry point as well as the start-page form.
    page.set_viewport_size(dict(width=1280,height=1000))
    page.goto(os.environ.get('ANA_E2E_WEB', 'http://127.0.0.1:3211'),wait_until='networkidle')
    page.get_by_role('button',name='워크스페이스 추가',exact=True).click()
    dialog = page.get_by_role('dialog',name='워크스페이스 추가')
    dialog.get_by_role('tab',name='GitHub 저장소').click()
    dialog.get_by_role('textbox',name='GitHub 저장소 주소').fill('https://github.com/owner/demo')
    expect(page.locator('#ws-name')).to_have_value('demo')
    expect(dialog.get_by_role('button',name='기존 워크스페이스 열기')).to_be_visible()
    page.locator('#ws-branch').click()
    page.get_by_role('option',name='feature',exact=True).click()
    page.route('**/workspaces',lambda route: route.fulfill(status=409,json={'detail':'fixture clone failure'}) if route.request.method == 'POST' else route.fulfill(json={'workspaces':[]}))
    submitted=[]
    page.on('request',lambda request: submitted.append(request.post_data_json) if request.method=='POST' and request.url.endswith('/workspaces') else None)
    dialog.get_by_role('button',name='만들고 열기').click()
    expect(dialog.get_by_role('alert')).to_contain_text('fixture clone failure')
    assert submitted[-1]['clone_url']=='https://github.com/owner/demo'
    assert submitted[-1]['branch']=='feature'
    assert page.locator('#start-name').count()==1 and page.locator('#ws-name').count()==1
    page.keyboard.press('Escape')
    expect(dialog).not_to_be_visible()
    page.set_viewport_size(dict(width=390,height=844))
    page.get_by_role('button',name='프로젝트 목록 열기 또는 닫기').first.click()
    page.get_by_role('button',name='워크스페이스 추가',exact=True).click()
    dialog.get_by_role('tab',name='GitHub 저장소').click()
    expect(page.locator('#ws-clone')).to_be_visible()
    assert dialog.evaluate('(e)=>e.scrollWidth <= e.clientWidth')
    assert not errors,errors
    # The project icon occupies the disclosure slot, including empty icons.
    page.set_viewport_size(dict(width=1280,height=1000))
    projects=[dict(id='project',name='Icon project',path='/tmp/project',icon='🧩',branch='',parent_id=None,archived=False),dict(id='blank',name='Blank project',path='/tmp/blank',icon='',branch='',parent_id=None,archived=False),dict(id='child',name='Feature child',path='/tmp/child',icon='',branch='feature',parent_id='project',archived=False)]
    page.route('**/workspaces',lambda route: route.fulfill(json={'workspaces':projects}))
    page.goto(os.environ.get('ANA_E2E_WEB', 'http://127.0.0.1:3211')+'/ui-harness/github',wait_until='networkidle')
    disclosure=page.get_by_role('button',name='Icon project 브랜치',exact=True)
    blank=page.get_by_role('button',name='Blank project 브랜치',exact=True)
    page.mouse.move(1000,10)
    expect(disclosure.locator('[data-project-icon]')).to_have_css('opacity','1')
    expect(disclosure.locator('svg')).to_have_css('opacity','0')
    expect(blank.locator('[data-project-icon]')).to_have_css('width','16px')
    icon_label=page.get_by_role('button',name='Icon project',exact=True)
    blank_label=page.get_by_role('button',name='Blank project',exact=True)
    assert abs(icon_label.bounding_box()['x']-blank_label.bounding_box()['x'])<1
    icon_label.hover()
    expect(disclosure.locator('[data-project-icon]')).to_have_css('opacity','0')
    expect(disclosure.locator('svg')).to_have_css('opacity','1')
    disclosure.click()
    expect(page.get_by_role('button',name='Feature child',exact=True)).to_be_visible()
    disclosure.click()
    expect(page.get_by_role('button',name='Feature child',exact=True)).not_to_be_visible()
    assert not errors,errors
    browser.close()
print('PASS GitHub selection, branch, auto-name, existing open, create payload, all React Bits components, details dialog, completed state, mobile wrapping, bottom-only glow, square icon, desktop/mobile sidebar GitHub dialog, icon disclosure hover and branch toggle')
