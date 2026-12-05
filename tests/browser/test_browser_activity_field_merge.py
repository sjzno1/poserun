"""C.3 activities 字段级并发合并（浏览器 e2e）：双标签页各改各字段合并都不丢；
旗标关＝旧行为（后写覆盖、无横幅无版本提示、不写新列）逐字节旧语义；
别处删除 → 本端陈旧编辑命中墓碑，绝不复活且编辑保留；
删除冲突 → 破坏性操作转人工（不自动合并、不自动重试），行未删除后可再删成功。AGPL-3.0

与 gear（r20）四条 e2e 同模式，另证一条活动表专属口径：km/分钟表单与 m/秒存储单位的往返
在真实浏览器链路上不产生伪时间戳（距离未改则时间戳不动）。
"""
from threading import Thread
import json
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
    app.config['MANUAL_ENTRY_ENABLED'] = True
    # 旗标单一事实来源＝模块级变量（register_running 从 env/config 同步；preview 未注册则手动置位）
    _rs.ACTIVITY_FIELD_MERGE_ENABLED = bool(merge)
    _rs.JOURNAL_FIELD_MERGE_ENABLED = False
    _rs.GEAR_FIELD_MERGE_ENABLED = False
    user, err = app.extensions['poserun_auth'].register_user('runner_a', PASSWORD, '同名跑者')
    assert not err
    return app


def login(page, base):
    page.goto(base + '/manual-entry')
    page.locator('#loginUsername').fill('runner_a')
    page.locator('#loginPassword').fill(PASSWORD)
    with page.expect_navigation(wait_until='load'):
        page.locator('#loginBtn').click()
    expect(page.locator('#manualList')).to_be_visible()


def open_editor(page):
    page.locator('#manualList button', has_text='编辑').first.click()
    expect(page.locator('#manualCancel')).to_be_visible()
    page.wait_for_timeout(300)     # dashboard 旗标探针落地后才会有「已载入 第 N 版」


def seed(store, uid):
    # add_manual 返回 (行, 是否新建)：去重路径也可能回既有行，取第一个元素
    return store.add_manual(uid, {'start_time': '2026-11-16T07:30:00+08:00', 'distance_m': 5200,
                                  'duration_s': 1860, 'avg_hr': 152, 'notes': '原始备注'})[0]


def teardown_module(module):
    _rs.ACTIVITY_FIELD_MERGE_ENABLED = False


def test_two_tabs_different_fields_keep_both_editors(tmp_path):
    app = make_app(tmp_path, merge=True)
    store = app.extensions['running_store']
    auth = app.extensions['poserun_auth']
    uid = next(u['id'] for u in auth.list_users() if u['username'] == 'runner_a')
    aid = seed(store, uid)['id']
    server, thread, base = serve(app)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome')
            context = browser.new_context()
            page = context.new_page()
            login(page, base)
            second = context.new_page()
            second.goto(base + '/manual-entry')
            expect(second.locator('#manualList li')).to_have_count(1)
            # 两个标签页先后进入编辑态；A 先保存备注，令 B 载入时的基线过期
            open_editor(page)
            expect(page.locator('#manualFormTitle')).to_contain_text('已载入 第 1 版')
            open_editor(second)
            expect(second.locator('#manualFormTitle')).to_contain_text('已载入 第 1 版')
            time.sleep(1.1)  # 字段时间戳精度到微秒，留 1s 让「谁较新」判定不依赖调度运气
            page.locator('#manualNotes').fill('甲改的备注')
            page.locator('#manualSubmit').click()
            expect(page.locator('#manualStatus')).to_contain_text('已更正（第 1 版）')
            second.locator('#manualDistance').fill('9.5')     # 乙只改距离（km→m 换算往返）
            second.locator('#manualSubmit').click()
            expect(second.locator('#manualStatus')).to_contain_text('字段级合并后自动重试 1 次')
            expect(second.locator('#manualStatus')).to_contain_text('保留本机编辑：距离')
            expect(second.locator('#manualStatus')).to_contain_text('采用服务器较新版本：备注')
            expect(second.locator('#manualSyncBanner')).to_be_hidden()
            # 两端各改各的字段 → 都在，没人被静默覆盖；未碰的字段保持原值
            with store.conn() as conn:
                row = conn.execute('SELECT * FROM activities WHERE id=?', (aid,)).fetchone()
            assert row['notes'] == '甲改的备注'
            assert row['distance_m'] == 9500
            assert row['duration_s'] == 1860 and row['avg_hr'] == 152
            assert row['revision'] == 2
            stamps = json.loads(row['field_stamps_json'])
            assert stamps['start_time'] == row['imported_at']    # 没碰的字段时间戳不刷新
            assert stamps['duration_s'] == row['imported_at']
            assert stamps['distance_m'] > row['imported_at']
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_flag_off_keeps_legacy_last_write_wins(tmp_path):
    app = make_app(tmp_path, merge=False)
    store = app.extensions['running_store']
    auth = app.extensions['poserun_auth']
    uid = next(u['id'] for u in auth.list_users() if u['username'] == 'runner_a')
    aid = seed(store, uid)['id']
    server, thread, base = serve(app)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome')
            context = browser.new_context()
            page = context.new_page()
            login(page, base)
            second = context.new_page()
            second.goto(base + '/manual-entry')
            open_editor(page)
            open_editor(second)
            # 关态：标题不加版本提示，也不出现同步横幅（旧页面行为不变的口径）
            expect(page.locator('#manualFormTitle')).not_to_contain_text('已载入')
            expect(page.locator('#manualSyncBanner')).to_be_hidden()
            time.sleep(1.1)
            page.locator('#manualNotes').fill('甲备注')
            page.locator('#manualSubmit').click()
            expect(page.locator('#manualList')).to_contain_text('甲备注')   # 落库并刷新（legacy 提示会被刷新清空，不断言）
            second.locator('#manualNotes').fill('乙备注')     # 同一字段两端都改
            second.locator('#manualSubmit').click()
            # 关态：横幅永不出现，合并字样永不进入提示（基线 legacy 路径原样，含其
            # 「保存提示随后被列表刷新清空」的既有行为——本片不改关态一个字）
            expect(second.locator('#manualSyncBanner')).to_be_hidden()
            expect(second.locator('#manualFormTitle')).not_to_contain_text('已载入')
            # 旧行为原样保留：后写覆盖前写；不报 409；新列零写入
            with store.conn() as conn:
                row = conn.execute('SELECT * FROM activities WHERE id=?', (aid,)).fetchone()
            assert row['notes'] == '乙备注'
            assert row['field_stamps_json'] is None
            assert row['revision'] == 2                        # 既有版本链行为本就如此
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_deleted_elsewhere_not_resurrected_and_edit_kept(tmp_path):
    app = make_app(tmp_path, merge=True)
    store = app.extensions['running_store']
    auth = app.extensions['poserun_auth']
    uid = next(u['id'] for u in auth.list_users() if u['username'] == 'runner_a')
    aid = seed(store, uid)['id']
    server, thread, base = serve(app)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome')
            context = browser.new_context()
            page = context.new_page()
            login(page, base)
            open_editor(page)
            page.locator('#manualNotes').fill('别处删除前写的备注')
            assert store.soft_delete(uid, aid) is True        # 模拟别处已删除（墓碑＋revision bump）
            page.locator('#manualSubmit').click()
            expect(page.locator('#manualStatus')).to_contain_text('该记录已删除')
            expect(page.locator('#manualSyncBanner')).to_contain_text('绝不自动复活')
            expect(page.locator('#manualNotes')).to_have_value('别处删除前写的备注')
            with store.conn() as conn:
                row = conn.execute('SELECT deleted_at, notes FROM activities WHERE id=?', (aid,)).fetchone()
            assert row['deleted_at'] is not None               # 删除保持删除：活行未复活
            assert row['notes'] == '原始备注'                   # 陈旧编辑绝不写入墓碑行
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_delete_conflict_needs_human_and_row_survives(tmp_path):
    app = make_app(tmp_path, merge=True)
    store = app.extensions['running_store']
    auth = app.extensions['poserun_auth']
    uid = next(u['id'] for u in auth.list_users() if u['username'] == 'runner_a')
    aid = seed(store, uid)['id']
    server, thread, base = serve(app)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome')
            context = browser.new_context()
            page = context.new_page()
            login(page, base)
            second = context.new_page()
            second.goto(base + '/manual-entry')
            expect(second.locator('#manualList li')).to_have_count(1)
            time.sleep(1.1)
            open_editor(page)                                  # A 端载入 rev0 后改备注 → rev1
            page.locator('#manualNotes').fill('甲先改的备注')
            page.locator('#manualSubmit').click()
            expect(page.locator('#manualStatus')).to_contain_text('已更正（第 1 版）')
            # B 端列表仍是 rev0 的旧行：点删除 → 陈旧基线 → 409 转人工
            second.on('dialog', lambda dialog: dialog.accept())
            second.locator('#manualList button', has_text='删除').first.click()
            expect(second.locator('#manualSyncBanner')).to_contain_text('删除未执行')
            expect(second.locator('#manualSyncBanner')).to_contain_text('需先人工核对')
            expect(second.locator('#manualStatus')).to_contain_text('需人工确认')
            with store.conn() as conn:
                row = conn.execute('SELECT deleted_at, revision FROM activities WHERE id=?', (aid,)).fetchone()
            assert row['deleted_at'] is None and row['revision'] == 1   # 未自动重试、未删除
            # 列表已刷新为服务器最新：B 端再点删除（新基线 rev1）→ 成功
            second.locator('#manualList button', has_text='删除').first.click()
            expect(second.locator('#manualStatus')).to_contain_text('已删除')
            expect(second.locator('#manualList li')).to_have_count(0)
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()
