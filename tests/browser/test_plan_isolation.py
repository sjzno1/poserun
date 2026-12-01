# P3 缺口批切片⑨ 一周计划草案浏览器隔离契约（pytest＋Playwright 真 Chrome）。AGPL-3.0
# 锁定：真实 DOM 渲染（非 stub）、数字忠实（面板文案与 API 载荷/独立 EWMA 参考一致）、
# A/B 同名隔离、保存→确认→撤销交互、开关门控（旗标关＝面板不渲染＋API 404＋旧功能不受影响）、
# 三主题令牌、窄屏无溢出、零外部请求（仅总览页历史 bootcdn 基线，已被拦截）。
import json
import math
from datetime import datetime, timedelta, timezone
from threading import Thread
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import pytest

pytest.importorskip('playwright')
from playwright.sync_api import sync_playwright, expect  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from running.preview import create_app  # noqa: E402

BJT = timezone(timedelta(hours=8))
PASSWORD = 'Plan-Browser-9x!'
LEGACY_EXTERNAL = 'https://cdn.bootcdn.net/ajax/libs/font-awesome/4.7.0/css/font-awesome.min.css'
NO_DATA = '暂无足够数据，无法生成训练计划草案。'
DISCLAIMER = '训练参考草案，非医疗建议，需你确认后执行。草案数字来自你已有的分析数据，由确定性规则生成，不构成诊断或训练处方。'

# 独立参考（与实现同参、独立直式）：男参考 hrmax190/hrrest60，EWMA CTL42/ATL7，阈值 -30/-10/1.5
RUN_TRIMP = 60 * (150 - 60) / (190 - 60) * 0.64 * math.exp(1.92 * (150 - 60) / (190 - 60))
FALLBACK_TRIMP = 15.0
BALANCED_PATTERN = (('easy', 0.18), ('quality', 0.14), ('rest', 0.0),
                    ('easy', 0.18), ('quality', 0.14), ('rest', 0.0), ('long', 0.36))
HIGH_PATTERN = (('easy', 0.20), ('recovery', 0.10), ('rest', 0.0),
                ('easy', 0.20), ('recovery', 0.10), ('rest', 0.0), ('long', 0.40))
DAY_LABELS = {'easy': '轻松跑', 'quality': '质量课', 'recovery': '恢复跑', 'rest': '休息', 'long': '长距离'}


def ref_level(tsb, ratio):
    if tsb is None:
        return 'unknown'
    if tsb < -30:
        return 'deep'
    if tsb < -10:
        return 'high'
    if ratio is not None and ratio > 1.5:
        return 'spike'
    return 'balanced'


def ref_factor(level):
    return {'deep': 0.8, 'high': 0.9, 'spike': 1.0, 'balanced': 1.1, 'unknown': 1.0}[level]


def ref_pattern(level):
    if level == 'deep':
        return HIGH_PATTERN  # 深疲劳在测试种子中不出现；此处仅兜底
    if level in ('high', 'spike'):
        return HIGH_PATTERN
    return BALANCED_PATTERN


def ewma_reference(daily):
    """90 天窗口（today-89..today）独立 EWMA；返回 (tsb=前一日值, ratio=当日更新后 atl/ctl)。"""
    ctl = atl = 0.0
    tsb = 0.0
    for k in range(89, -1, -1):
        v = daily.get(k, 0.0)
        tsb = ctl - atl
        ctl += (v - ctl) / 42
        atl += (v - atl) / 7
    return tsb, (atl / ctl if ctl else None)


def ref_days(level, base_km, week_start):
    factor = ref_factor(level)
    target = round(base_km * factor, 1)
    days = []
    for i, (t, r) in enumerate(ref_pattern(level)):
        d = (week_start + timedelta(days=i)).isoformat()
        if t == 'rest':
            days.append({'date': d, 'type': t, 'km': None, 'text': DAY_LABELS[t]})
        else:
            km = round(base_km * factor * r, 1)
            days.append({'date': d, 'type': t, 'km': km,
                         'text': '%s %.1f 公里' % (DAY_LABELS[t], km)})
    return target, days


def http_json(base, path, token=None, method='GET', body=None):
    req = Request(base + path, method=method)
    if token:
        req.add_header('Authorization', 'Bearer ' + token)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        req.add_header('Content-Type', 'application/json')
    try:
        with urlopen(req, data, timeout=15) as r:
            return r.status, json.loads(r.read().decode())
    except HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode())
        except Exception:
            return e.code, {}


def test_plan_isolation_browser(tmp_path):
    app = create_app(tmp_path)
    for flag in ('MANUAL_ENTRY_ENABLED', 'TRAINING_STATS_ENABLED', 'LOAD_ENABLED',
                 'TRAINING_PLAN_ENABLED'):
        app.config[flag] = True
    auth = app.extensions['poserun_auth']
    users = {}
    for name in ('plan_a', 'plan_b'):
        user, err = auth.register_user(name, PASSWORD, '计划浏览器同名')
        assert not err
        users[name] = user['id']
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        tokens = {}
        for name in ('plan_a', 'plan_b'):
            s, j = http_json(base, '/api/auth/login', method='POST',
                             body={'username': name, 'password': PASSWORD})
            assert s == 200, j
            tokens[name] = j['token']

        now_utc = datetime.now(timezone.utc)
        today = now_utc.astimezone(BJT).date()
        this_monday = today - timedelta(days=today.weekday())
        next_monday = this_monday + timedelta(days=7)

        # A 种子：最近 12 个完整自然周、每周 3 次（周一/三/五，BJT 正午）60min hr150 5.0km
        # → 各星期均为 balanced；基线周＝上周 15.0km → 目标 16.5km
        a_daily = {}
        for w in range(1, 13):
            for off in (0, 2, 4):
                run_day = this_monday - timedelta(weeks=w) + timedelta(days=off)
                k = (today - run_day).days
                a_daily[k] = a_daily.get(k, 0.0) + RUN_TRIMP
        for k in sorted(a_daily):
            start = (datetime.combine(today - timedelta(days=k), datetime.min.time(), tzinfo=BJT)
                     + timedelta(hours=12)).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            s, j = http_json(base, '/api/running/activities', tokens['plan_a'],
                             method='POST',
                             body={'start_time': start, 'distance_km': 5.0,
                                   'duration_min': 60, 'avg_hr': 150,
                                   'notes': 'A-UNIQUE-计划隔离' if k == today.weekday() + 7 else None})
            assert s == 201, j
        ref_a_tsb, ref_a_ratio = ewma_reference(a_daily)
        assert -10 <= ref_a_tsb and ref_a_ratio <= 1.5   # 种子前提：balanced
        last_monday = next_monday - timedelta(days=14)
        a_target, a_days = ref_days('balanced', 15.0, next_monday)
        assert a_target == 16.5

        # B 种子：上周日一次 30min 无 hr（fallback 15）3.0km；各星期均为 spike。
        b_day = this_monday - timedelta(days=1)
        b_daily = {(today - b_day).days: FALLBACK_TRIMP}
        b_start = (datetime.combine(b_day, datetime.min.time(), tzinfo=BJT)
                   + timedelta(hours=12)).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        s, j = http_json(base, '/api/running/activities', tokens['plan_b'], method='POST',
                         body={'start_time': b_start, 'distance_km': 3.0, 'duration_min': 30,
                               'notes': 'B-UNIQUE-计划隔离'})
        assert s == 201, j
        ref_b_tsb, ref_b_ratio = ewma_reference(b_daily)
        assert -10 <= ref_b_tsb and ref_b_ratio > 1.5    # 种子前提：spike
        b_target, b_days = ref_days('spike', 3.0, next_monday)
        assert b_target == 3.0

        # HTTP 边界：匿名 401、owner 伪造无效、方法守卫
        s, _ = http_json(base, '/api/running/plan')
        assert s == 401
        s, forged = http_json(base, '/api/running/plan?owner=%d&user_id=%d'
                              % (users['plan_a'], users['plan_a']), tokens['plan_b'])
        s2, own = http_json(base, '/api/running/plan', tokens['plan_b'])
        assert s == 200 and s2 == 200
        # owner 伪造无效：返回 B 本人计划（基线 3.0km），不见 A 的 15.0/16.5
        fp, op = dict(forged['plan']), dict(own['plan'])
        fp.pop('generated_at'); op.pop('generated_at')
        assert forged['saved'] is False and fp == op
        assert forged['plan']['base']['distance_km'] == 3.0
        assert forged['plan']['volume_target_km'] != 16.5
        s, _ = http_json(base, '/api/running/plan', tokens['plan_a'], method='DELETE')
        assert s == 405

        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome',
                                        ignore_default_args=['--disable-back-forward-cache'])
            ctx = browser.new_context(viewport={'width': 390, 'height': 844})
            externals = []

            def route(r):
                if urlsplit(r.request.url).netloc == urlsplit(base).netloc:
                    r.continue_()
                else:
                    externals.append(r.request.url)
                    r.abort()

            ctx.route('**/*', route)
            page = ctx.new_page()

            def login(name):
                page.locator('#loginUsername').fill(name)
                page.locator('#loginPassword').fill(PASSWORD)
                with page.expect_navigation(wait_until='load'):
                    page.locator('#loginBtn').click()
                page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)

            def wait_panel():
                page.wait_for_function(
                    '() => document.querySelectorAll("#planPanel .plan-days li").length >= 7',
                    timeout=15000)

            def api_get(path):
                return page.evaluate("""async (path) => {
                    const r = await fetch(path, {cache: 'no-store',
                        headers: {Authorization: 'Bearer ' + localStorage.getItem('poserun_token')}});
                    return {status: r.status, body: await r.json()};
                }""", path)

            # ---- A：真实 DOM 渲染＋数字忠实（与独立 EWMA 参考一致）----
            page.goto(base + '/training.html')
            login('plan_a')
            wait_panel()
            externals_at_render = len(externals)   # 页面加载基线（历史 bootcdn 字体）之后的增量
            api = api_get('/api/running/plan')
            assert api['status'] == 200
            payload = api['body']
            assert payload['saved'] is False and payload['version'] is None
            plan = payload['plan']
            assert plan['has_plan'] is True
            assert plan['level'] == 'balanced'
            assert plan['week_start'] == next_monday.isoformat()
            assert plan['base'] == {'week_start': last_monday.isoformat(),
                                    'distance_km': 15.0}
            assert plan['volume_target_km'] == a_target
            assert abs(plan['evidence']['values']['current_tsb'] - ref_a_tsb) < 1e-6
            assert abs(plan['evidence']['values']['acute_chronic_ratio'] - ref_a_ratio) < 1e-6
            assert plan['evidence']['window']['base_week'] == last_monday.isoformat()
            for got, want in zip(plan['days'], a_days):
                assert got['date'] == want['date'] and got['type'] == want['type']
                assert got['km'] == want['km'] and got['text'] == want['text']
            # DOM 文案与 API 载荷逐条一致（textContent 渲染，无改写）
            panel_text = page.locator('#planPanel').inner_text()
            for d in plan['days']:
                assert d['text'] in panel_text, d['text']
            assert ('周跑量目标 16.5 公里 · 参考周 %s 起 15.00 公里'
                    % last_monday.isoformat()) in panel_text
            expect(page.locator('#planPanel .plan-badge')).to_have_text('草案 · 未保存')
            assert DISCLAIMER in page.content()
            assert 'A-UNIQUE' not in page.content()   # notes 不进计划

            # 交互：调整 day1（quality→easy、km 3.0）→ 保存 → v1 草稿
            day1 = page.locator('#planPanel .plan-days li').nth(1)
            day1.locator('select.plan-type').select_option('easy')
            day1.locator('input.plan-km').fill('3.0')
            page.locator('#planSave').click()
            page.wait_for_function(
                "() => document.querySelector('#planPanel .plan-badge') && "
                "document.querySelector('#planPanel .plan-badge').textContent.includes('v1')",
                timeout=15000)
            api1 = api_get('/api/running/plan')
            assert api1['body']['saved'] is True and api1['body']['version'] == 1
            assert api1['body']['status'] == 'draft'
            assert api1['body']['plan']['days'][1]['type'] == 'easy'
            assert api1['body']['plan']['days'][1]['km'] == 3.0
            assert api1['body']['plan']['days'][1]['text'] == '轻松跑 3.0 公里'
            # 再调整（day1 km 3.0→3.3）→ 保存 → v2＋diff 相对 v1
            page.evaluate("""() => {
                const d = document.querySelector('#planPanel .plan-days li:nth-child(2)');
                d.querySelector('input.plan-km').value = '3.3';
            }""")
            page.locator('#planSave').click()
            page.wait_for_function(
                "() => document.querySelector('#planPanel .plan-badge').textContent.includes('v2')",
                timeout=15000)
            api2 = api_get('/api/running/plan')
            assert api2['body']['version'] == 2
            assert {'day': 1, 'field': 'km', 'from': 3.0, 'to': 3.3} in api2['body']['diff']
            assert {'day': 1, 'field': 'type', 'from': 'easy', 'to': 'easy'} not in api2['body']['diff']
            diff_text = page.locator('#planPanel .plan-diff').inner_text()
            assert '周二 距离 3.0 公里 → 3.3 公里' in diff_text
            # 确认 → confirmed
            page.locator('#planConfirm').click()
            page.wait_for_function(
                "() => document.querySelector('#planPanel .plan-badge').textContent.includes('已确认')",
                timeout=15000)
            api3 = api_get('/api/running/plan')
            assert api3['body']['status'] == 'confirmed'
            assert api3['body']['versions'][0]['confirmed_at'] is not None
            # 撤销 → 软删 v2、回退 v1
            page.locator('#planUndo').click()
            page.wait_for_function(
                "() => document.querySelector('#planPanel .plan-badge').textContent.includes('v1')",
                timeout=15000)
            api4 = api_get('/api/running/plan')
            assert api4['body']['version'] == 1
            assert api4['body']['plan']['days'][1]['km'] == 3.0
            assert [v['version'] for v in api4['body']['versions']] == [2, 1]
            assert api4['body']['versions'][0]['deleted'] is True
            # 交互全程（保存/确认/撤销）零新增外部请求
            assert externals[externals_at_render:] == [], externals[externals_at_render:]
            # 重新生成（GET 读回当前版本 v1；数字仍忠实）
            page.reload()
            page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
            wait_panel()
            externals_at_render = len(externals)   # reload 后刷新基线（历史 bootcdn 字体）
            api5 = api_get('/api/running/plan')
            assert api5['body']['version'] == 1 and api5['body']['saved'] is True

            # 窄屏无横向溢出；宽屏正常
            assert page.evaluate('document.documentElement.scrollWidth') <= 391
            page.set_viewport_size({'width': 1280, 'height': 900})
            wait_panel()
            assert page.evaluate('document.documentElement.scrollWidth') <= 1281
            page.set_viewport_size({'width': 390, 'height': 844})

            # 三主题：徽标色来自 token，随主题变化且非空
            badges = []
            for theme in ('clarion', 'nightlab', 'fieldnote'):
                page.evaluate('(t) => document.documentElement.setAttribute("data-theme", t)', theme)
                page.wait_for_timeout(120)
                color = page.evaluate("""() => getComputedStyle(
                    document.querySelector('#planPanel .plan-badge')).color""")
                assert color and color != 'none', theme
                badges.append(color)
            assert len(set(badges)) == 3, badges
            page.evaluate('() => document.documentElement.setAttribute("data-theme", "clarion")')

            # 计划面板交互全程零新增外部请求（页面加载的历史 bootcdn 基线除外）
            assert externals[externals_at_render:] == [], externals[externals_at_render:]

            # ---- 登出 → 同名 B：只见本人 spike 计划，不见 A 数字 ----
            with page.expect_navigation(wait_until='load'):
                page.locator('#navLogoutBtn').evaluate('(e)=>e.click()')
            page.goto(base + '/training.html')
            login('plan_b')
            wait_panel()
            api_b = api_get('/api/running/plan')
            pb = api_b['body']['plan']
            assert pb['has_plan'] is True and pb['level'] == 'spike'
            assert pb['volume_target_km'] == b_target
            assert abs(pb['evidence']['values']['current_tsb'] - ref_b_tsb) < 1e-6
            assert abs(pb['evidence']['values']['acute_chronic_ratio'] - ref_b_ratio) < 1e-6
            b_text = page.locator('#planPanel').inner_text()
            for d in pb['days']:
                assert d['text'] in b_text, d['text']
            assert '16.5' not in b_text and '15.00' not in b_text   # A 的目标/基线数字不见
            assert 'A-UNIQUE' not in page.content() and 'B-UNIQUE' not in page.content()

            # ---- 开关关闭：页面 200、面板不渲染、API 404、旧联动功能不受影响 ----
            with page.expect_navigation(wait_until='load'):
                page.locator('#navLogoutBtn').evaluate('(e)=>e.click()')
            app.config['TRAINING_PLAN_ENABLED'] = False
            resp = page.goto(base + '/training.html')
            assert resp.status == 200
            login('plan_a')
            page.wait_for_timeout(800)
            assert page.locator('#planPanel').count() == 0, '旗标关＝面板不渲染'
            s, j = http_json(base, '/api/auth/login', method='POST',
                             body={'username': 'plan_a', 'password': PASSWORD})
            assert s == 200, j
            fresh = j['token']
            s, _ = http_json(base, '/api/running/plan', fresh)
            assert s == 404
            s, _ = http_json(base, '/api/running/plan', fresh, method='PUT',
                             body={'week_start': next_monday.isoformat(),
                                   'volume_target_km': 10.0, 'days': []})
            assert s == 404
            # 其他功能不受影响：总览页负荷入口仍在（preview 无跑姿分析路由，旧联动检查不适用）
            page.goto(base + '/')
            expect(page.locator('#loadEntry')).to_be_visible(timeout=15000)
            assert page.evaluate("""() => getComputedStyle(
                document.getElementById('navLoadItem')).display""") != 'none'

            # ---- 恢复开关：面板回来，读到 A 的已保存版本 v1 ----
            app.config['TRAINING_PLAN_ENABLED'] = True
            page.goto(base + '/training.html')
            page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
            wait_panel()
            api6 = api_get('/api/running/plan')
            assert api6['body']['saved'] is True and api6['body']['version'] == 1
            browser.close()

            # 外部请求白名单：仅总览/登录页既有 bootcdn 字体样式（历史基线，已被拦截）
            assert set(externals) <= {LEGACY_EXTERNAL}, externals
    finally:
        server.shutdown()
        thread.join(timeout=10)
