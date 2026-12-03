"""C.1 训练日志字段级并发合并（浏览器 e2e）：双标签页各改各字段 → 两端都不丢；
旗标关＝旧路径（后写静默覆盖前写）零变化；离线保存显示横幅且不丢本地编辑；
别处删除后本端保存不复活条目、编辑保留在表单。AGPL-3.0"""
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
    _rs.JOURNAL_FIELD_MERGE_ENABLED = bool(merge)
    user, err = app.extensions['poserun_auth'].register_user('runner_a', PASSWORD, '同名跑者')
    assert not err
    return app


def login(page, base):
    page.goto(base + '/journal')
    page.locator('#loginUsername').fill('runner_a')
    page.locator('#loginPassword').fill(PASSWORD)
    with page.expect_navigation(wait_until='load'):
        page.locator('#loginBtn').click()
    expect(page.locator('#journalList')).to_be_visible()


def open_editor(page):
    page.locator('#journalList button', has_text='编辑').first.click()
    expect(page.locator('#journalCancel')).to_be_visible()


def teardown_module(module):
    _rs.JOURNAL_FIELD_MERGE_ENABLED = False


def test_two_tabs_different_fields_keep_both_editors(tmp_path):
    app = make_app(tmp_path, merge=True)
    store = app.extensions['running_store']
    auth = app.extensions['poserun_auth']
    uid = next(u['id'] for u in auth.list_users() if u['username'] == 'runner_a')
    jid = store.add_journal(uid, {'entry_date': '2026-11-18', 'body': '原始正文',
                                  'private_notes': '原始私密'})['id']
    server, thread, base = serve(app)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome')
            context = browser.new_context()
            page = context.new_page()
            login(page, base)
            second = context.new_page()
            second.goto(base + '/journal')
            expect(second.locator('#journalList li')).to_have_count(1)
            # 两个标签页先后进入编辑态；A 先保存，令 B 载入时的基线过期
            open_editor(page)
            expect(page.locator('#journalFormTitle')).to_contain_text('已载入 第 1 版')
            open_editor(second)
            expect(second.locator('#journalFormTitle')).to_contain_text('已载入 第 1 版')
            time.sleep(1.1)  # 字段时间戳精度到微秒，留 1s 让「谁较新」判定不依赖调度运气
            page.locator('#journalBody').fill('标签页甲的正文')
            page.locator('#journalSubmit').click()
            expect(page.locator('#journalStatus')).to_contain_text('已保存更改')
            second.locator('#journalPrivate').fill('标签页乙的私密')
            second.locator('#journalSubmit').click()
            expect(second.locator('#journalStatus')).to_contain_text('字段级合并后自动重试 1 次')
            expect(second.locator('#journalStatus')).to_contain_text('保留本机编辑：私密备注')
            expect(second.locator('#journalStatus')).to_contain_text('采用服务器较新版本：训练记录')
            expect(second.locator('#journalSyncBanner')).to_be_hidden()
            # 两端各改各的字段 → 都在，没人被静默覆盖
            row = store.journal(uid, jid)
            assert row['body'] == '标签页甲的正文'
            assert row['private_notes'] == '标签页乙的私密'
            assert row['revision'] == 2
            browser.close()
    finally:
        server.shutdown(); thread.join()


def test_flag_off_keeps_legacy_last_write_wins(tmp_path):
    app = make_app(tmp_path, merge=False)
    store = app.extensions['running_store']
    auth = app.extensions['poserun_auth']
    uid = next(u['id'] for u in auth.list_users() if u['username'] == 'runner_a')
    jid = store.add_journal(uid, {'entry_date': '2026-11-18', 'body': '原始正文',
                                  'private_notes': '原始私密'})['id']
    server, thread, base = serve(app)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome')
            context = browser.new_context()
            page = context.new_page()
            login(page, base)
            second = context.new_page()
            second.goto(base + '/journal')
            open_editor(page)
            open_editor(second)
            # 关态：编辑态标题不加版本提示，也不出现同步横幅（旧页面逐字节不变的口径）
            expect(page.locator('#journalFormTitle')).not_to_contain_text('已载入')
            expect(page.locator('#journalSyncBanner')).to_be_hidden()
            time.sleep(1.1)
            page.locator('#journalBody').fill('标签页甲的正文')
            page.locator('#journalSubmit').click()
            expect(page.locator('#journalStatus')).to_contain_text('已保存更改')
            second.locator('#journalPrivate').fill('标签页乙的私密')
            second.locator('#journalSubmit').click()
            expect(second.locator('#journalStatus')).to_contain_text('已保存更改')
            expect(second.locator('#journalStatus')).not_to_contain_text('合并')
            # 旧行为原样保留：后写覆盖前写，且不带 base_revision 也不报 409
            row = store.journal(uid, jid)
            assert row['body'] == '原始正文'
            assert row['private_notes'] == '标签页乙的私密'
            assert row['revision'] == 2
            browser.close()
    finally:
        server.shutdown(); thread.join()


def test_offline_save_shows_banner_and_keeps_local_edit(tmp_path):
    app = make_app(tmp_path, merge=True)
    store = app.extensions['running_store']
    auth = app.extensions['poserun_auth']
    uid = next(u['id'] for u in auth.list_users() if u['username'] == 'runner_a')
    jid = store.add_journal(uid, {'entry_date': '2026-11-18', 'body': '原始正文'})['id']
    server, thread, base = serve(app)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome')
            context = browser.new_context()
            page = context.new_page()
            login(page, base)
            open_editor(page)
            page.locator('#journalBody').fill('离线里写的正文')
            page.context.set_offline(True)
            page.locator('#journalSubmit').click()
            expect(page.locator('#journalSyncBanner')).to_be_visible()
            expect(page.locator('#journalSyncBanner')).to_contain_text('不会静默丢弃')
            expect(page.locator('#journalBody')).to_have_value('离线里写的正文')
            assert store.journal(uid, jid)['body'] == '原始正文'
            page.context.set_offline(False)
            page.locator('#journalSubmit').click()
            expect(page.locator('#journalStatus')).to_contain_text('已保存更改')
            expect(page.locator('#journalSyncBanner')).to_be_hidden()
            assert store.journal(uid, jid)['body'] == '离线里写的正文'
            browser.close()
    finally:
        server.shutdown(); thread.join()


def test_deleted_elsewhere_not_resurrected_and_edit_kept(tmp_path):
    app = make_app(tmp_path, merge=True)
    store = app.extensions['running_store']
    auth = app.extensions['poserun_auth']
    uid = next(u['id'] for u in auth.list_users() if u['username'] == 'runner_a')
    jid = store.add_journal(uid, {'entry_date': '2026-11-18', 'body': '原始正文'})['id']
    server, thread, base = serve(app)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome')
            context = browser.new_context()
            page = context.new_page()
            login(page, base)
            second = context.new_page()
            second.goto(base + '/journal')
            open_editor(second)
            second.locator('#journalBody').fill('别处删除前写的正文')
            store.delete_journal(uid, jid)  # 模拟别处（另一设备/API）已软删除，墓碑保留
            second.locator('#journalSubmit').click()
            expect(second.locator('#journalStatus')).to_contain_text('日志不存在')
            expect(second.locator('#journalBody')).to_have_value('别处删除前写的正文')
            assert store.journal(uid, jid) is None  # 删除保持删除：活行未复活
            with store.conn() as conn:
                tombstone = conn.execute('SELECT deleted_at FROM journal WHERE id=?', (jid,)).fetchone()
            assert tombstone['deleted_at'] is not None
            browser.close()
    finally:
        server.shutdown(); thread.join()
