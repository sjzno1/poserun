"""P3 切片⑩ 专业界面整理·周报信息层级＋无障碍一致性：真 Chrome 隔离门。AGPL-3.0
werkzeug 临时服务＋临时 SQLite＋playwright chromium（installed Chrome）＋no_proxy='*' 零生产接触。
覆盖验收：1 heading 层级/关键指标先于明细；2 数值对齐＋单位邻接；3 图表文字替代；4 缺测不连线；
5 键盘可达＋焦点可见；6 零外网请求＋375px 不溢出；7 三主题对比度＋偏好持久。
"""
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from threading import Thread
from urllib.parse import urlsplit

os.environ['no_proxy'] = '*'
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from running.preview import create_app

PW = 'Synthetic-local-only'

CONTRAST_JS = """
() => {
  const lum = (rgb) => {
    const f = c => { c /= 255; return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4); };
    const [r, g, b] = rgb.match(/[\\d.]+/g).map(Number);
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  };
  const bgOf = (el) => {
    let n = el;
    while (n && n !== document.documentElement) {
      const bg = getComputedStyle(n).backgroundColor;
      if (bg && bg !== 'transparent' && !bg.startsWith('rgba(0, 0, 0, 0)')) return bg;
      n = n.parentElement;
    }
    return getComputedStyle(document.body).backgroundColor;
  };
  const ratio = (el) => {
    const cs = getComputedStyle(el);
    const l1 = lum(cs.color), l2 = lum(bgOf(el));
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  };
  const targets = [...document.querySelectorAll(
    'main h1, .week-distance, .week-metrics td, .week-panel .rm-evidence, .week-activities a, .week-chart-panel figcaption')];
  return targets.map(el => ({ sel: el.className || el.tagName, ratio: ratio(el) }));
}
"""


def build_app(tmp):
    app = create_app(tmp)
    app.config['WEEKLY_REPORT_ENABLED'] = True
    app.config['TRAINING_STATS_ENABLED'] = True
    now = datetime.now(timezone.utc)
    # 周界与产品 weekly_report 的 DEFAULT_ZONE='Asia/Shanghai' 同口径（周报契约：周一起始，
    # 北京时间；页面 caption「月度合计（北京时间）」＋#weekZone 选择器）。此前按 UTC 算周一：
    # 每周 UTC 周日 16:00-24:00（=CST 周日夜至周一早 8 点）fixture 活动整体落入后端“上周”桶，
    # weekly 三项断言在该窗口确定性红（r42d 12-07 04:19-05:03 CST 四轮全红根因），其余时刻绿。
    # 时间窗缺陷属测试侧，产品输出符合规格，故只修 fixture。
    local = now.astimezone(ZoneInfo('Asia/Shanghai'))
    monday = (local.replace(hour=0, minute=0, second=0, microsecond=0)
              - timedelta(days=local.weekday())).astimezone(timezone.utc)
    store = app.extensions['running_store']
    users = {}
    for name in ('runner_a', 'runner_b'):
        user, err = app.extensions['poserun_auth'].register_user(name, PW, '同名跑者')
        assert not err
        users[name] = user['id']
    for dt, dist, dur in [(monday + timedelta(days=1), 12340, 3600),
                          (monday + timedelta(days=3), 5000, 1500),
                          (monday - timedelta(days=3), 8000, 2400)]:
        store.add(users['runner_a'], dict(start_time=dt.isoformat(), source='fit', sport='running',
                                          distance_m=dist, duration_s=dur))
    # runner_b：本周距离缺测（不补零），上周空周（暂无记录）
    store.add(users['runner_b'], dict(start_time=(monday + timedelta(days=2)).isoformat(), source='fit',
                                      sport='running', distance_m=None, duration_s=1800))
    return app


def login(page, base, name):
    page.goto(base + '/weekly-report')
    page.locator('#loginUsername').fill(name)
    page.locator('#loginPassword').fill(PW)
    page.locator('#loginBtn').click()


def test_weekly_hierarchy_units_chart_keyboard_offline(tmp_path):
    app = build_app(tmp_path)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever); thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    requests = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', ignore_default_args=['--disable-back-forward-cache'])
            ctx = browser.new_context(viewport={'width': 1280, 'height': 900})
            def route(r):
                requests.append(r.request.url)
                if urlsplit(r.request.url).netloc == urlsplit(base).netloc:
                    r.continue_()
                else:
                    r.abort()
            ctx.route('**/*', route)
            page = ctx.new_page()
            login(page, base, 'runner_a')
            expect(page.locator('#reportWeeks')).to_contain_text('17.34 km')
            page.wait_for_timeout(300)

            # 验收6：零外网请求（周报页加载全程仅 loopback）
            external = [u for u in requests if urlsplit(u).netloc != urlsplit(base).netloc]
            assert external == [], f'周报页出现外部请求：{external}'

            # 验收1：语义 heading 层级不跳级；关键指标先于明细
            hierarchy = page.evaluate("""() => {
              const hs = [...document.querySelectorAll('main h1, main h2, main h3, main h4, main h5, main h6')];
              const levels = hs.map(h => Number(h.tagName[1]));
              let ok = true;
              for (let i = 1; i < levels.length; i++) if (levels[i] > levels[i-1] + 1) ok = false;
              const panels = [...document.querySelectorAll('.week-panel')].map(panel => {
                const h3s = [...panel.querySelectorAll('h3')].map(h => h.textContent);
                const dist = panel.querySelector('.week-distance');
                const list = panel.querySelector('.week-activities');
                const before = !list || (dist && (dist.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING));
                return { h3s, metricsBeforeDetails: !!before };
              });
              return { levels, h1Count: levels.filter(l => l === 1).length, noSkip: ok, panels };
            }""")
            assert hierarchy['h1Count'] == 1
            assert hierarchy['noSkip'], f"heading 跳级：{hierarchy['levels']}"
            assert hierarchy['levels'][0] == 1
            assert len(hierarchy['panels']) == 2
            for panel in hierarchy['panels']:
                assert panel['h3s'] == ['关键指标', '活动明细']
                assert panel['metricsBeforeDetails']

            # 验收2：数值＋单位单文本节点不拆行；指标列右对齐＋等宽数字＋列对齐
            units = page.evaluate("""() => {
              const dist = document.querySelector('.week-panel .week-distance');
              const cs = getComputedStyle(dist);
              const tds = [...document.querySelectorAll('.week-panel .week-metrics td.num')];
              const rights = tds.map(td => Math.round(td.getBoundingClientRect().right));
              const perPanel = [...document.querySelectorAll('.week-panel')].map(panel => {
                const r = [...panel.querySelectorAll('.week-metrics td.num')].map(td => Math.round(td.getBoundingClientRect().right));
                return new Set(r).size <= 1;
              });
              return {
                distText: dist.textContent, distSingleText: dist.childNodes.length === 1,
                distNowrap: cs.whiteSpace === 'nowrap', distTabular: cs.fontVariantNumeric.includes('tabular-nums'),
                tdAlign: tds.every(td => getComputedStyle(td).textAlign === 'right'),
                tdTabular: tds.every(td => getComputedStyle(td).fontVariantNumeric.includes('tabular-nums')),
                tdSingleText: tds.every(td => td.childNodes.length === 1),
                columnsAligned: perPanel.every(Boolean),
              };
            }""")
            assert units['distText'] == '17.34 km'
            assert units['distSingleText'] and units['distNowrap'] and units['distTabular']
            assert units['tdAlign'] and units['tdTabular'] and units['tdSingleText']
            assert units['columnsAligned']

            # 验收3＋4：图表 role=img＋aria-label＋figcaption；柱状不连线
            chart = page.evaluate("""() => {
              const svg = document.querySelector('#weekChart svg');
              const cap = document.querySelector('#weekChart figcaption');
              return {
                role: svg.getAttribute('role'), label: svg.getAttribute('aria-label'),
                caption: cap ? cap.textContent : null,
                rects: svg.querySelectorAll('rect').length,
                polylines: svg.querySelectorAll('polyline').length,
                paths: svg.querySelectorAll('path').length,
                lines: [...svg.querySelectorAll('line')].map(l => [l.getAttribute('y1'), l.getAttribute('y2')]),
              };
            }""")
            assert chart['role'] == 'img'
            assert '本周：17.34 km' in chart['label'] and '上周：8.00 km' in chart['label']
            assert chart['caption'] and '17.34 km' in chart['caption'] and '8.00 km' in chart['caption']
            assert chart['rects'] == 2
            assert chart['polylines'] == 0 and chart['paths'] == 0
            assert all(y1 == y2 for y1, y2 in chart['lines']), '唯一连线须为水平基线（装饰轴）'

            # 验收5：键盘 Tab 全可达＋焦点可见＋无 tabindex 陷阱
            kb = page.evaluate("""() => {
              const trap = [...document.querySelectorAll('main [tabindex]')].filter(e => Number(e.getAttribute('tabindex')) > 0);
              return { trapCount: trap.length };
            }""")
            assert kb['trapCount'] == 0
            page.evaluate("() => document.activeElement && document.activeElement.blur()")
            stops, seen = [], set()
            for _ in range(60):
                page.keyboard.press('Tab')
                info = page.evaluate("""() => {
                  const el = document.activeElement;
                  if (!el || el === document.body) return null;
                  const cs = getComputedStyle(el);
                  return { id: el.id || '', href: el.getAttribute('href') || '', tag: el.tagName,
                           text: (el.textContent || '').trim().slice(0, 20),
                           inMain: !!el.closest('main'),
                           focusVisible: cs.outlineStyle !== 'none' && cs.outlineWidth !== '0px' };
                }""")
                if info is None:
                    continue
                key = f"{info['id']}|{info['href']}|{info['text']}"
                if stops and key == stops[0]['key']:
                    break
                if key in seen:
                    continue
                seen.add(key)
                info['key'] = key
                stops.append(info)
            ids = [s['id'] for s in stops]
            hrefs = [s['href'] for s in stops]
            assert 'weekZone' in ids, f'时区选择不可键盘到达：{ids}'
            for href in ('/activities.html#1', '/activities.html#2', '/activities.html#3'):
                assert href in hrefs, f'活动链接不可键盘到达：{href}'
            home_stops = [i for i, s in enumerate(stops) if s['text'] == '返回总览']
            assert home_stops, '返回总览不可键盘到达'
            assert ids.index('weekZone') < hrefs.index('/activities.html#1') < home_stops[0], 'tab 顺序不合理'
            # 焦点可见断言限周报内容（main 内交互）；共享侧栏导航焦点样式属全站 P4 范围，不在本刀改
            main_stops = [s for s in stops if s['inMain']]
            assert len(main_stops) >= 5, f'周报内键盘停驻不足：{main_stops}'
            assert all(s['focusVisible'] for s in main_stops), f'键盘焦点不可见：{[s for s in main_stops if not s["focusVisible"]]}'

            # 验收7：三主题对比度达标（WCAG AA 4.5:1）＋无串色（token 生效）
            # 用既有主题 select 切换（服务端偏好优先于 localStorage 是既有机制，不可只改 local）
            for theme in ('clarion', 'nightlab', 'fieldnote'):
                page.locator('.theme-bar select').select_option(theme)
                page.wait_for_timeout(300)
                applied = page.evaluate("() => document.documentElement.dataset.theme")
                assert applied == theme, f'主题未应用：{applied}'
                ratios = page.evaluate(CONTRAST_JS)
                assert len(ratios) >= 8, f'对比度采样不足：{ratios}'
                for row in ratios:
                    assert row['ratio'] >= 4.5, f'{theme} 对比度不足：{row}'

            # 验收6：375px 窄屏不溢出、不横向滚动
            page.set_viewport_size({'width': 375, 'height': 700})
            page.wait_for_timeout(250)
            narrow = page.evaluate("""() => ({
              sw: document.documentElement.scrollWidth, iw: window.innerWidth,
              distVisible: !!document.querySelector('.week-distance') &&
                document.querySelector('.week-distance').getBoundingClientRect().right <= window.innerWidth,
            })""")
            assert narrow['sw'] <= 375, f'窄屏横向溢出：{narrow}'
            assert narrow['distVisible']
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_weekly_missing_no_connect_narrow(tmp_path):
    app = build_app(tmp_path)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever); thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', ignore_default_args=['--disable-back-forward-cache'])
            ctx = browser.new_context(viewport={'width': 375, 'height': 700})
            ctx.route('**/*', lambda r: r.continue_() if urlsplit(r.request.url).netloc == urlsplit(base).netloc else r.abort())
            page = ctx.new_page()
            login(page, base, 'runner_b')
            expect(page.locator('#reportWeeks')).to_contain_text('距离缺测，暂不合计')
            expect(page.locator('#reportWeeks')).to_contain_text('暂无记录')
            page.wait_for_timeout(300)
            # 验收4：缺测/空周不画柱、不跨缺口连线；缺口处文字说明
            chart = page.evaluate("""() => {
              const svg = document.querySelector('#weekChart svg');
              return {
                rects: svg.querySelectorAll('rect').length,
                polylines: svg.querySelectorAll('polyline').length,
                paths: svg.querySelectorAll('path').length,
                label: svg.getAttribute('aria-label'),
                notes: [...svg.querySelectorAll('text')].map(t => t.textContent),
              };
            }""")
            assert chart['rects'] == 0, '缺测不画柱（不补零）'
            assert chart['polylines'] == 0 and chart['paths'] == 0, '不跨缺口连线'
            assert '缺测' in chart['notes'] and '暂无记录' in chart['notes']
            assert chart['label'] == '本周：缺测；上周：暂无记录'
            # 验收6：缺测长文案在 375px 不溢出
            narrow = page.evaluate("""() => ({
              sw: document.documentElement.scrollWidth,
              missingVisible: [...document.querySelectorAll('.week-distance-missing')]
                .every(e => e.getBoundingClientRect().right <= window.innerWidth),
            })""")
            assert narrow['sw'] <= 375, f'缺测文案窄屏溢出：{narrow}'
            assert narrow['missingVisible']
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_weekly_theme_switch_persists(tmp_path):
    app = build_app(tmp_path)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever); thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', ignore_default_args=['--disable-back-forward-cache'])
            ctx = browser.new_context(viewport={'width': 1280, 'height': 900})
            ctx.route('**/*', lambda r: r.continue_() if urlsplit(r.request.url).netloc == urlsplit(base).netloc else r.abort())
            page = ctx.new_page()
            login(page, base, 'runner_a')
            expect(page.locator('#reportWeeks')).to_contain_text('17.34 km')
            # 既有主题机制：顶栏外观选择 → localStorage 持久 → 刷新保留（机制不改）
            page.locator('.theme-bar select').select_option('nightlab')
            page.wait_for_timeout(300)
            assert page.evaluate("() => localStorage.getItem('running-management.theme')") == 'nightlab'
            assert page.evaluate("() => document.documentElement.dataset.theme") == 'nightlab'
            page.reload()
            expect(page.locator('#reportWeeks')).to_contain_text('17.34 km')
            assert page.evaluate("() => document.documentElement.dataset.theme") == 'nightlab'
            # 周报时区偏好同样持久（既有机制）
            page.locator('#weekZone').select_option('UTC')
            expect(page.locator('#reportWeeks')).to_contain_text('UTC')
            page.reload()
            expect(page.locator('#reportWeeks')).to_contain_text('UTC')
            assert page.evaluate("() => document.documentElement.dataset.theme") == 'nightlab'
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def check_activity_ui(page, base, capture=None):
    page.goto(base + '/')
    expect(page.locator('#recentActivities li')).to_have_count(3)
    assert 'T00:' not in page.locator('#weeklyEvidence').inner_text()
    expect(page.locator('.sidebar-section', has_text='系统')).to_have_count(1)
    assert page.evaluate('''() => {
        const r=document.querySelector('.theme-bar select').getBoundingClientRect();
        const note=document.querySelector('.rm-grid .rm-evidence:last-child');
        return r.right<=innerWidth-12 && note.scrollHeight<=note.clientHeight+1 &&
          note.getBoundingClientRect().bottom<=note.parentElement.getBoundingClientRect().bottom;
    }''')
    if capture:
        capture('overview')
    page.locator('a[href="/activities.html"]').filter(has_text='导入 FIT / 活动档案').click()
    expect(page.locator('#activitiesList li').first).to_contain_text('时长 0:25:00 · 均配 5′00″/km')
    file = page.get_by_label('导入 FIT/GPX/TCX', exact=False).first
    file.focus()
    page.keyboard.press('Tab')
    expect(page.locator('#fitForm button')).to_be_focused()
    page.keyboard.press('Shift+Tab')
    expect(file).to_be_focused()
    file.set_input_files(dict(name='训练.gpx', mimeType='application/xml', buffer=b'<gpx/>'))
    expect(page.locator('#fitFileInfo')).to_have_text('训练.gpx · 6 B')
    if capture:
        capture('list')
    ratios = page.evaluate('''() => {
        const lum = c => c.match(/[0-9]+/g).slice(0,3).reduce((sum,v,i)=>{
            v/=255;return sum+[.2126,.7152,.0722][i]*(v<=.04045?v/12.92:((v+.055)/1.055)**2.4);
        },0);
        const contrast=(sel,bg)=>{
            const s=getComputedStyle(document.querySelector(sel));
            const a=lum(s.color),b=lum(getComputedStyle(document.querySelector(bg)).backgroundColor);
            return s.opacity==='1'?(Math.max(a,b)+.05)/(Math.min(a,b)+.05):0;
        };
        const btn=document.querySelector('#fitForm button');btn.disabled=true;
        const disabled=contrast('#fitForm button','#fitForm button');btn.disabled=false;
        return {body:contrast('main h1','body'),secondary:contrast('#fitFileInfo','#fitForm'),disabled};
    }''')
    if page.locator('html').get_attribute('data-theme') == 'nightlab':
        assert min(ratios.values()) >= 4.5, ratios
    page.locator('#activitiesList li a').first.click()
    expect(page.locator('#activityFields')).to_contain_text('5.00 km')
    expect(page.locator('#activityFields small')).to_have_count(3)
    expect(page.locator('#activityFields small').first).to_contain_text('UTC ')
    if capture:
        capture('detail')
    page.goto(base + '/training-stats')
    expect(page.locator('#statsMonths svg')).to_contain_text('km')
    first = page.locator('#statsMonths tbody tr').first
    expect(first).to_be_visible()
    page.locator('.stats-scroll').evaluate('e=>e.scrollIntoView({block:"start",behavior:"instant"})')
    assert first.evaluate('''e=>{
        const r=e.getBoundingClientRect(),w=e.closest('.stats-scroll');
        return r.top>=document.querySelector('.topbar').getBoundingClientRect().bottom &&
          r.bottom<=innerHeight && w.scrollWidth<=w.clientWidth+1 && r.right<=innerWidth;
    }''')
    if capture:
        capture('running-trend')
    return ratios


def test_weekly_other_pages_smoke(tmp_path):
    """其他页不受影响冒烟（DOM 逐字节基线对比在 ops 证据目录另行执行）。"""
    app = build_app(tmp_path)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever); thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', ignore_default_args=['--disable-back-forward-cache'])
            ctx = browser.new_context(viewport={'width': 1280, 'height': 900})
            ctx.route('**/*', lambda r: r.continue_() if urlsplit(r.request.url).netloc == urlsplit(base).netloc else r.abort())
            page = ctx.new_page()
            login(page, base, 'runner_a')
            expect(page.locator('#reportWeeks')).to_contain_text('17.34 km')
            page.goto(base + '/')
            expect(page.locator('#weeklyKm')).to_have_text('17.34 km')
            page.goto(base + '/training-stats')
            expect(page.locator('#statsMonths table')).to_be_visible()
            expect(page.locator('#statsTrend svg')).to_have_attribute('role', 'img')
            check_activity_ui(page, base)
            page.set_viewport_size({'width':390, 'height':844})
            with page.expect_response('**/api/profile/theme'):
                page.locator('[data-theme-select]').first.select_option('nightlab')
            check_activity_ui(page, base)
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()
