"""C.2 gear 字段级并发合并（浏览器 e2e）：双标签页各改各字段合并都不丢；
旗标关＝旧行为（后写覆盖、无横幅无版本提示、不写新列）逐字节旧语义；
别处退役 → 本端陈旧编辑命中墓碑，绝不复活且编辑保留；
退役冲突 → 破坏性操作转人工（不自动合并、不自动重试），行未退役。AGPL-3.0"""
from threading import Thread
import time
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from running.preview import create_app
from running import running_store as _rs

PASSWORD = 'Synthetic-local-only'


def serve(app):
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever); thread.start()
    return server, thread, f'http://127.0.0.1:{server.server_port}'


def make_app(tmp_path, merge):
    app = create_app(tmp_path)
    app.config['GEAR_ENABLED'] = True
    app.config['MANUAL_ENTRY_ENABLED'] = True
    # 旗标单一事实来源＝模块级变量（register_running 从 env/config 同步；preview 未注册则手动置位）
    _rs.GEAR_FIELD_MERGE_ENABLED = bool(merge)
    _rs.JOURNAL_FIELD_MERGE_ENABLED = False
    user, err = app.extensions['poserun_auth'].register_user('runner_a', PASSWORD, '同名跑者')
    assert not err
    return app


def login(page, base):
    page.goto(base + '/gear')
    page.locator('#loginUsername').fill('runner_a')
    page.locator('#loginPassword').fill(PASSWORD)
    with page.expect_navigation(wait_until='load'):
        page.locator('#loginBtn').click()
    expect(page.locator('#gearList')).to_be_visible()


def open_editor(page):
    page.locator('#gearList button', has_text='编辑').first.click()
    expect(page.locator('#gearCancel')).to_be_visible()


def seed(store, uid):
    return store.add_gear(uid, {'name': '原始鞋名', 'brand_model': '牌A', 'started_on': '2026-01-01',
                                'notes': '原始备注', 'max_distance_km': 600})


def teardown_module(module):
    _rs.GEAR_FIELD_MERGE_ENABLED = False


def test_two_tabs_different_fields_keep_both_editors(tmp_path):
    app = make_app(tmp_path, merge=True)
    store = app.extensions['running_store']
    auth = app.extensions['poserun_auth']
    uid = next(u['id'] for u in auth.list_users() if u['username'] == 'runner_a')
    gid = seed(store, uid)['id']
    server, thread, base = serve(app)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome')
            context = browser.new_context()
            page = context.new_page()
            login(page, base)
            second = context.new_page()
            second.goto(base + '/gear')
            expect(second.locator('#gearList li')).to_have_count(1)
            # 两个标签页先后进入编辑态；A 先保存改名，令 B 载入时的基线过期
            open_editor(page)
            expect(page.locator('#gearFormTitle')).to_contain_text('已载入 第 1 版')
            open_editor(second)
            expect(second.locator('#gearFormTitle')).to_contain_text('已载入 第 1 版')
            time.sleep(1.1)  # 字段时间戳精度到微秒，留 1s 让「谁较新」判定不依赖调度运气
            page.locator('#gearName').fill('甲改的名')
            page.locator('#gearSubmit').click()
            expect(page.locator('#gearStatus')).to_contain_text('已保存更改')
            second.locator('#gearNotes').fill('乙改的备注')
            second.locator('#gearSubmit').click()
            expect(second.locator('#gearStatus')).to_contain_text('字段级合并后自动重试 1 次')
            expect(second.locator('#gearStatus')).to_contain_text('保留本机编辑：备注')
            expect(second.locator('#gearStatus')).to_contain_text('采用服务器较新版本：名称')
            expect(second.locator('#gearSyncBanner')).to_be_hidden()
            # 两端各改各的字段 → 都在，没人被静默覆盖
            with store.conn() as conn:
                row = conn.execute('SELECT * FROM gear WHERE id=?', (gid,)).fetchone()
            assert row['name'] == '甲改的名'
            assert row['notes'] == '乙改的备注'
            assert row['revision'] == 2
            browser.close()
    finally:
        server.shutdown(); thread.join()


def test_flag_off_keeps_legacy_last_write_wins(tmp_path):
    app = make_app(tmp_path, merge=False)
    store = app.extensions['running_store']
    auth = app.extensions['poserun_auth']
    uid = next(u['id'] for u in auth.list_users() if u['username'] == 'runner_a')
    gid = seed(store, uid)['id']
    server, thread, base = serve(app)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome')
            context = browser.new_context()
            page = context.new_page()
            login(page, base)
            second = context.new_page()
            second.goto(base + '/gear')
            open_editor(page)
            open_editor(second)
            # 关态：标题不加版本提示，也不出现同步横幅（旧页面行为不变的口径）
            expect(page.locator('#gearFormTitle')).not_to_contain_text('已载入')
            expect(page.locator('#gearSyncBanner')).to_be_hidden()
            time.sleep(1.1)
            page.locator('#gearName').fill('甲名')
            page.locator('#gearSubmit').click()
            expect(page.locator('#gearStatus')).to_contain_text('已保存更改')
            second.locator('#gearName').fill('乙名')     # 同一字段两端都改
            second.locator('#gearSubmit').click()
            expect(second.locator('#gearStatus')).to_contain_text('已保存更改')
            expect(second.locator('#gearStatus')).not_to_contain_text('合并')
            # 旧行为原样保留：后写覆盖前写；不报 409；新列零写入
            with store.conn() as conn:
                row = conn.execute('SELECT * FROM gear WHERE id=?', (gid,)).fetchone()
            assert row['name'] == '乙名'
            assert row['field_stamps_json'] is None and row['revision'] == 0
            browser.close()
    finally:
        server.shutdown(); thread.join()


def test_retired_elsewhere_not_resurrected_and_edit_kept(tmp_path):
    app = make_app(tmp_path, merge=True)
    store = app.extensions['running_store']
    auth = app.extensions['poserun_auth']
    uid = next(u['id'] for u in auth.list_users() if u['username'] == 'runner_a')
    gid = seed(store, uid)['id']
    server, thread, base = serve(app)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome')
            context = browser.new_context()
            page = context.new_page()
            login(page, base)
            open_editor(page)
            page.locator('#gearNotes').fill('别处退役前写的备注')
            assert store.retire_gear(uid, gid) is True   # 模拟别处设备已退役（墓碑+revision bump）
            page.locator('#gearSubmit').click()
            expect(page.locator('#gearStatus')).to_contain_text('该跑鞋已退役')
            expect(page.locator('#gearSyncBanner')).to_contain_text('绝不自动复活')
            expect(page.locator('#gearNotes')).to_have_value('别处退役前写的备注')
            with store.conn() as conn:
                row = conn.execute('SELECT deleted_at, notes FROM gear WHERE id=?', (gid,)).fetchone()
            assert row['deleted_at'] is not None          # 退役保持退役：活行未复活
            assert row['notes'] == '原始备注'              # 陈旧编辑绝不写入墓碑行
            browser.close()
    finally:
        server.shutdown(); thread.join()


def test_retire_conflict_needs_human_and_row_stays_active(tmp_path):
    app = make_app(tmp_path, merge=True)
    store = app.extensions['running_store']
    auth = app.extensions['poserun_auth']
    uid = next(u['id'] for u in auth.list_users() if u['username'] == 'runner_a')
    gid = seed(store, uid)['id']
    server, thread, base = serve(app)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome')
            context = browser.new_context()
            page = context.new_page()
            login(page, base)
            second = context.new_page()
            second.goto(base + '/gear')
            expect(second.locator('#gearList li')).to_have_count(1)
            time.sleep(1.1)
            open_editor(page)                              # A 端载入 rev0 后改名 → rev1
            page.locator('#gearName').fill('甲先改的名')
            page.locator('#gearSubmit').click()
            expect(page.locator('#gearStatus')).to_contain_text('已保存更改')
            # B 端列表仍是 rev0 的旧行：点退役 → 陈旧基线 → 409 转人工
            second.on('dialog', lambda dialog: dialog.accept())
            second.locator('#gearList button', has_text='退役').first.click()
            expect(second.locator('#gearSyncBanner')).to_contain_text('退役未执行')
            expect(second.locator('#gearSyncBanner')).to_contain_text('需先人工核对')
            expect(second.locator('#gearStatus')).to_contain_text('需人工确认')
            with store.conn() as conn:
                row = conn.execute('SELECT deleted_at, revision FROM gear WHERE id=?', (gid,)).fetchone()
            assert row['deleted_at'] is None and row['revision'] == 1   # 未自动重试、未退役
            # 列表已刷新为服务器最新：B 端再点退役（新基线 rev1）→ 成功
            second.locator('#gearList button', has_text='退役').first.click()
            expect(second.locator('#gearStatus')).to_contain_text('已退役')
            browser.close()
    finally:
        server.shutdown(); thread.join()
