# P3 缺口批切片⑦ 训练建议页浏览器隔离契约（pytest＋Playwright 真 Chrome）。AGPL-3.0
# 锁定：真实 DOM 渲染（非 stub）、数字忠实（evidence 与上游 API 一致）、A/B 同名隔离、
# 开关门控（页面/API 404＋导航/总览入口隐藏＋其他功能不受影响）、三主题令牌、
# 窄屏无溢出、零外部请求（仅总览页历史 bootcdn 基线，已被拦截）。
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

from _restore_gate import wait_restore
from running.preview import create_app  # noqa: E402

BJT = timezone(timedelta(hours=8))
PASSWORD = 'Advice-Browser-7q!'
LEGACY_EXTERNAL = 'https://cdn.bootcdn.net/ajax/libs/font-awesome/4.7.0/css/font-awesome.min.css'
NO_DATA = '暂无足够数据，无法生成训练建议。'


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


def ref_trimp(dur, hr):
    """独立直式（男参考：hrmax190/hrrest60，exp1.92）——与 load_analysis 同参。"""
    d = (hr - 60) / (190 - 60)
    return dur * d * 0.64 * math.exp(1.92 * d)


def test_advice_isolation_browser(tmp_path):
    app = create_app(tmp_path)
    for flag in ('MANUAL_ENTRY_ENABLED', 'TRAINING_STATS_ENABLED', 'LOAD_ENABLED',
                 'TRAINING_ADVICE_ENABLED'):
        app.config[flag] = True
    auth = app.extensions['poserun_auth']
    users = {}
    for name in ('advice_a', 'advice_b'):
        user, err = auth.register_user(name, PASSWORD, '建议浏览器同名')
        assert not err
        users[name] = user['id']
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        tokens = {}
        for name in ('advice_a', 'advice_b'):
            s, j = http_json(base, '/api/auth/login', method='POST',
                             body={'username': name, 'password': PASSWORD})
            assert s == 200, j
            tokens[name] = j['token']

        # A 种子（相对 today 的固定偏移，锚定 BJT 正午避日期边界 flake）：
        # 慢性底＋近期激增 → TSB≈-61.1（deep-fatigue）、ACWR≈3.79（spike），跨工作日稳定。
        now_utc = datetime.now(timezone.utc)
        today = now_utc.astimezone(BJT).date()
        seed = [(40, 60, 150, 5.0), (16, 30, None, 5.0),
                (12, 60, 150, 10.0), (9, 60, 150, 10.0), (6, 60, 150, 10.0),
                (4, 90, 165, 10.0), (2, 90, 165, 10.0), (0, 90, 165, 10.0)]
        for k, dur, hr, km in seed:
            start = (datetime.combine(today - timedelta(days=k), datetime.min.time(), tzinfo=BJT)
                     + timedelta(hours=12)).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            body = {'start_time': start, 'distance_km': km, 'duration_min': dur,
                    'notes': 'A-UNIQUE-建议隔离' if k == 40 else None}
            if hr is not None:
                body['avg_hr'] = hr
            s, j = http_json(base, '/api/running/activities', tokens['advice_a'],
                             method='POST', body=body)
            assert s == 201, j

        # 独立手算参考（EWMA CTL42/ATL7，窗口 today-89..today；TSB_n=CTL_{n-1}-ATL_{n-1}）
        daily = {k: (ref_trimp(dur, hr) if hr else 15.0) for k, dur, hr, _ in seed}
        ctl = atl = 0.0
        ref_tsb = 0.0
        for k in range(89, -1, -1):
            v = daily.get(k, 0.0)
            ref_tsb = ctl - atl  # 前一日值（首日为种子 0）
            ctl += (v - ctl) / 42
            atl += (v - atl) / 7
        ref_ratio = atl / ctl
        assert ref_tsb < -30 and ref_ratio > 1.5  # 种子前提

        # HTTP 边界：匿名 401、非法 days 400、方法守卫、owner 伪造无效
        s, _ = http_json(base, '/api/running/training-advice')
        assert s == 401
        for bad in ('6', '366', 'abc', ''):
            s, _ = http_json(base, '/api/running/training-advice?days=' + bad, tokens['advice_a'])
            assert s == 400, bad
        s, _ = http_json(base, '/api/running/training-advice', tokens['advice_a'],
                         method='POST', body={})
        assert s == 405
        s, forged = http_json(base, '/api/running/training-advice?days=90&owner=%d&user_id=%d'
                              % (users['advice_a'], users['advice_a']), tokens['advice_b'])
        assert s == 200 and forged['has_advice'] is False and forged['advice'] == []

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

            def wait_items(n):
                page.wait_for_function(
                    '(n) => document.querySelectorAll("#adviceList li.ta-item").length >= n',
                    arg=n, timeout=15000)

            def api_get(path):
                return page.evaluate("""async (path) => {
                    const r = await fetch(path, {cache: 'no-store',
                        headers: {Authorization: 'Bearer ' + localStorage.getItem('poserun_token')}});
                    return {status: r.status, body: await r.json()};
                }""", path)

            # ---- A：真实 DOM 渲染＋数字忠实（evidence 与上游 API 全精度一致）----
            page.goto(base + '/training-advice')
            login('advice_a')
            wait_items(2)
            api = api_get('/api/running/training-advice?days=90')
            assert api['status'] == 200
            payload = api['body']
            assert payload['has_advice'] is True
            ids = [a['rule_id'] for a in payload['advice']]
            assert 'tsb-deep-fatigue' in ids and 'acwr-spike' in ids
            assert ids == sorted(ids, key=('tsb-deep-fatigue', 'tsb-high-fatigue', 'acwr-spike',
                                           'high-intensity-share', 'weekly-volume-jump',
                                           'load-balanced').index)
            # 与上游负荷 API 全精度一致（数字忠实，非改写）
            load_api = api_get('/api/running/load?days=90')
            assert load_api['status'] == 200
            ls = load_api['body']['summary']
            for a in payload['advice']:
                if a['evidence']['source'] == 'load_analysis.build_load':
                    v = a['evidence']['values']
                    for key in ('current_tsb', 'current_ctl', 'current_atl', 'acute_chronic_ratio'):
                        if key in v:
                            assert v[key] == ls[key], (a['rule_id'], key)
            assert abs(ls['current_tsb'] - ref_tsb) < 1e-6
            assert abs(ls['acute_chronic_ratio'] - ref_ratio) < 1e-6
            # 周规则若触发，证据与上游周统计一致（不插算）
            if 'weekly-volume-jump' in ids:
                stats_api = api_get('/api/running/stats/overview')
                assert stats_api['status'] == 200
                weeks = stats_api['body']['weekly_trend']
                wa = next(a for a in payload['advice'] if a['rule_id'] == 'weekly-volume-jump')
                assert wa['evidence']['window']['weeks'] == [weeks[-3]['week_start'], weeks[-2]['week_start']]
                assert wa['evidence']['values']['prev_distance_km'] == weeks[-3]['distance_km']
                assert wa['evidence']['values']['cur_distance_km'] == weeks[-2]['distance_km']
            # DOM 文案与 API 载荷逐条一致（textContent 渲染，无改写）
            list_text = page.locator('#adviceList').inner_text()
            for a in payload['advice']:
                assert a['text'] in list_text, a['rule_id']
                assert a['rule_id'] in list_text  # 证据行含规则 id
            expect(page.locator('#adviceDisclaimer')).to_have_text(payload['disclaimer'])
            meta_text = page.locator('#adviceMeta').inner_text()
            for want in ('advice-rules-1', '90 天', 'Asia/Shanghai', '-30', '1.5', '30', '10'):
                assert want in meta_text, want
            assert page.locator('#adviceEmpty').is_hidden()
            assert 'A-UNIQUE' not in page.content()  # 建议 payload 不含 notes

            # ---- 2.18.0 解释层：为什么这么练（details/summary）＋恢复上下文卡 ----
            n_adv = len(payload['advice'])
            expect(page.locator('#adviceList li.ta-item details.ta-why')).to_have_count(n_adv)
            expect(page.locator('#adviceList li.ta-item .ta-why summary')).to_have_count(n_adv)
            # 展开第一条：触发数据（source/窗口/数值原样）＋解读句＋引用，与 API 载荷一致
            first = page.locator('#adviceList li.ta-item details.ta-why').first
            first.locator('summary').click()
            assert page.evaluate("""() => {
                const d = document.querySelector('#adviceList li.ta-item details.ta-why');
                return d ? d.open : null;
            }""") is True
            why_body = first.locator('.ta-why-body').inner_text()
            a0 = payload['advice'][0]
            assert a0['evidence']['source'] in why_body, '触发数据须含 source'
            assert a0['why']['reading'] in why_body, '解读句须与 API 载荷一致'
            assert '为什么这么练' in page.locator('#adviceList li.ta-item .ta-why summary').first.inner_text()
            # 移动端窄屏下 details 可展开（原生控件，无 JS 依赖）
            assert page.evaluate('document.documentElement.scrollWidth') <= 391
            # 恢复上下文卡：A 尚无健康分片 → 四指标全『暂无』＋无数据注记（不推断）
            rc_items = page.locator('#recoveryList .rc-item')
            expect(rc_items).to_have_count(4)
            for i in range(4):
                expect(rc_items.nth(i).locator('.rc-value')).to_have_text('暂无')
            expect(page.locator('#recoveryNote')).to_contain_text('暂无近 7 天')
            # 口径面板含解释层版本
            expect(page.locator('#adviceMeta')).to_contain_text('advice-explain-1')

            # 种子 A 的健康分片（相对真实今天锚定）→ reload 后恢复卡显示数值
            store = app.extensions['running_store']
            end = datetime.now(BJT).date()
            iso = lambda k: (end - timedelta(days=k)).isoformat()
            store.save_health_shard(users['advice_a'], iso(1), 'sleep', {'total_minutes': 300.0})
            store.save_health_shard(users['advice_a'], iso(2), 'sleep', {'total_minutes': 360.0})
            store.save_health_shard(users['advice_a'], iso(1), 'body_battery', {'end': 55})
            page.reload()
            page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
            wait_items(2)
            rc_vals = [page.locator('#recoveryList .rc-item').nth(i).locator('.rc-value').inner_text()
                       for i in range(4)]
            assert '330' in rc_vals[0] and '分钟' in rc_vals[0], rc_vals   # 300/360 均值 330
            assert rc_vals[1] == '暂无' and rc_vals[2] == '暂无', rc_vals  # 压力/HRV 无数据
            assert '55' in rc_vals[3], rc_vals
            expect(page.locator('#recoveryNote')).to_contain_text(iso(6))
            # 恢复上下文 API 与 DOM 一致（数字忠实）
            api_rc = api_get('/api/running/training-advice?days=90')['body']['recovery_context']
            assert api_rc['sleep_avg_minutes'] == 330.0
            assert api_rc['body_battery_last_end'] == 55
            assert api_rc['stress_avg'] is None and api_rc['hrv_avg_ms'] is None

            # days 联动：30 天窗口（慢性底移出）仍渲染；口径行随窗口更新；恢复 90
            page.locator('#adviceDays').select_option('30')
            wait_items(2)
            expect(page.locator('#adviceMeta')).to_contain_text('30 天', timeout=10000)
            api30 = api_get('/api/running/training-advice?days=30')
            assert api30['body']['days'] == 30
            page.locator('#adviceDays').select_option('90')
            wait_items(2)
            expect(page.locator('#adviceMeta')).to_contain_text('90 天', timeout=10000)

            # reload 后仍真实渲染
            page.reload()
            page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
            wait_items(2)

            # 窄屏无横向溢出；宽屏正常
            assert page.evaluate('document.documentElement.scrollWidth') <= 391
            page.set_viewport_size({'width': 1280, 'height': 900})
            wait_items(2)
            assert page.evaluate('document.documentElement.scrollWidth') <= 1281
            page.set_viewport_size({'width': 390, 'height': 844})

            # 三主题：徽标色来自 token，随主题变化且非空
            badges = []
            for theme in ('clarion', 'nightlab', 'fieldnote'):
                page.evaluate('(t) => document.documentElement.setAttribute("data-theme", t)', theme)
                page.wait_for_timeout(120)
                color = page.evaluate("""() => getComputedStyle(
                    document.querySelector('#adviceList .ta-caution .ta-badge')).color""")
                assert color and color != 'none', theme
                badges.append(color)
            assert len(set(badges)) == 3, badges
            page.evaluate('() => document.documentElement.setAttribute("data-theme", "clarion")')

            # 建议页阶段外部请求必须为 0
            assert externals == [], externals

            # ---- 登出 → 同名 B：空态，不见 A 数据 ----
            with page.expect_navigation(wait_until='load'):
                page.locator('#navLogoutBtn').evaluate('(e)=>e.click()')
            page.goto(base + '/training-advice')
            # 登录成功触发 location.reload()；遮罩消失时 taLoad 可能还没返回。
            wait_restore(page, lambda: login('advice_b'), ('#adviceEmpty', '#adviceList'))
            expect(page.locator('#adviceEmpty')).to_be_visible(timeout=15000)
            expect(page.locator('#adviceEmpty')).to_have_text(NO_DATA)
            assert page.locator('#adviceList li.ta-item').count() == 0
            b_text = page.locator('main').inner_text()
            assert page.evaluate('(v) => v.toFixed(1)', ref_tsb) not in b_text
            assert page.evaluate('(v) => v.toFixed(2)', ref_ratio) not in b_text
            assert 'A-UNIQUE' not in page.content()

            # B 建一条本人活动（30min 无 hr → fallback 15）→ 只见本人形态：
            # 独立手算 TSB＝前一日 CTL-ATL＝种子 0 → load-balanced（info），文案 0.0
            s, j = http_json(base, '/api/running/activities', tokens['advice_b'], method='POST',
                             body={'start_time': (datetime.combine(today, datetime.min.time(), tzinfo=BJT)
                                                  + timedelta(hours=12)).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                                   'distance_km': 3.0, 'duration_min': 30, 'notes': 'B-UNIQUE-建议隔离'})
            assert s == 201, j
            page.reload()
            page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
            wait_items(1)
            b_list = page.locator('#adviceList').inner_text()
            assert '负荷与恢复基本平衡' in b_list
            assert '当前 TSB 为 0.0' in b_list  # 种子 0 的前一日值，非 A 的数值
            assert page.evaluate('(v) => v.toFixed(1)', ref_tsb) not in b_list
            assert page.evaluate('(v) => v.toFixed(2)', ref_ratio) not in b_list
            assert 'A-UNIQUE' not in page.content() and 'B-UNIQUE' not in page.content()
            # B 的恢复卡：A 的健康分片不可见 → 全『暂无』（owner 隔离）
            for i in range(4):
                expect(page.locator('#recoveryList .rc-item').nth(i).locator('.rc-value')).to_have_text('暂无')
            expect(page.locator('#recoveryNote')).to_contain_text('暂无近 7 天')

            # ---- 开关关闭：页面/API 404＋导航与总览入口隐藏＋其他功能不受影响 ----
            with page.expect_navigation(wait_until='load'):
                page.locator('#navLogoutBtn').evaluate('(e)=>e.click()')
            app.config['TRAINING_ADVICE_ENABLED'] = False
            resp = page.goto(base + '/training-advice')
            assert resp.status == 404
            s, j = http_json(base, '/api/auth/login', method='POST',
                             body={'username': 'advice_a', 'password': PASSWORD})
            assert s == 200, j
            fresh = j['token']
            s, _ = http_json(base, '/api/running/training-advice?days=90', fresh)
            assert s == 404
            page.goto(base + '/')
            login('advice_a')
            expect(page.locator('#adviceEntry')).to_be_hidden()
            assert page.evaluate("""() => getComputedStyle(document.getElementById('navAdviceItem')).display""") == 'none'
            # 其他功能不受影响：负荷入口仍在
            expect(page.locator('#loadEntry')).to_be_visible(timeout=15000)
            assert page.evaluate("""() => getComputedStyle(document.getElementById('navLoadItem')).display""") != 'none'

            # ---- 恢复开关：入口回来，页面可用 ----
            app.config['TRAINING_ADVICE_ENABLED'] = True
            page.reload()
            page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
            expect(page.locator('#adviceEntry')).to_be_visible(timeout=15000)
            assert page.evaluate("""() => getComputedStyle(document.getElementById('navAdviceItem')).display""") != 'none'
            page.goto(base + '/training-advice')
            page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
            wait_items(2)
            browser.close()

            # 外部请求白名单：仅总览页既有 bootcdn 字体样式（历史基线，已被拦截）
            assert set(externals) <= {LEGACY_EXTERNAL}, externals
    finally:
        server.shutdown()
        thread.join(timeout=10)
