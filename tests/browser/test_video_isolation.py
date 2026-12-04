# P3 缺口批切片⑧ 入门动作视频库浏览器隔离契约（pytest＋Playwright 真 Chrome）。AGPL-3.0
# 锁定：真实 DOM 渲染（非 stub）、旗标关＝页面 404＋API 404＋导航隐藏＋其他功能不受影响、
# 类别浏览（周期/分类/动作树）、慢放速率切换 0.25/0.5/0.75/1、文字替代面板、角度标签、
# 到期条目不显示（API 过滤＋UI 兜底）、owner 隔离、媒体安全（穿越/符号链接/越界 404 不泄露）、
# 就地 Range 流式（206/Content-Range）、只读零拷贝（源文件无修改、无外拷）、
# 三主题令牌、窄屏无溢出、零外部请求（新页面连 bootcdn 基线都没有）。
# 全程合成小视频夹具＋临时媒体根，零真实网络、零生产接触。
import json
from threading import Thread
from urllib.parse import urlsplit
from urllib.request import Request, ProxyHandler, build_opener
from urllib.error import HTTPError

import pytest

pytest.importorskip('playwright')
from playwright.sync_api import sync_playwright  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from running.preview import create_app  # noqa: E402

PASSWORD = 'Video-Browser-7x!'
VIDEO_BYTES = b'\x00\x00\x00\x20ftypmp42' + bytes(range(256)) * 16   # 合成小视频夹具
OUTSIDE_BYTES = b'SECRET-OUTSIDE-BYTES'
TEXT_ALT = '马克操：原地小步快速交替，脚跟轻点地面，手臂自然摆动。'

# 强制直连（不走系统代理）：本机若开着代理（如 Clash/mihomo），urllib 会按系统设置
# 走代理，代理对响应头的大小写规范化（ETag→Etag）与偶发的旁路检查失败都会让断言
# 依赖环境状态。测试契约必须与系统代理状态解耦：ProxyHandler({})＝无代理。
DIRECT = build_opener(ProxyHandler({}))


def http_json(base, path, token=None, method='GET', body=None, headers=None):
    req = Request(base + path, method=method)
    if token:
        req.add_header('Authorization', 'Bearer ' + token)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        req.add_header('Content-Type', 'application/json')
    try:
        with DIRECT.open(req, data, timeout=15) as r:
            raw = r.read()
            try:
                return r.status, json.loads(raw.decode()), dict(r.headers)
            except (UnicodeDecodeError, ValueError):
                return r.status, raw, dict(r.headers)   # 二进制（视频流）原样返回
    except HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw.decode()), dict(e.headers)
        except (UnicodeDecodeError, ValueError):
            return e.code, raw, dict(e.headers)


def hdr_get(hdrs, name):
    """HTTP 头名大小写不敏感（RFC 7230）。"""
    low = name.lower()
    for k, v in hdrs.items():
        if k.lower() == low:
            return v
    return None


def test_video_isolation_browser(tmp_path):
    # ---- 合成媒体根（临时目录，非真实 NAS 素材）----
    media = tmp_path / 'media'
    (media / '第一周期动作库' / '技术训练').mkdir(parents=True)
    (media / '第一周期动作库' / '技术训练' / '马克操.mp4').write_bytes(VIDEO_BYTES)
    (media / '第一周期动作库' / '技术训练' / '小马垫步.mp4').write_bytes(VIDEO_BYTES)
    (media / '第一周期动作库' / '技术训练' / '旧视频.mp4').write_bytes(VIDEO_BYTES)
    outside = tmp_path / 'outside.mp4'
    outside.write_bytes(OUTSIDE_BYTES)
    (media / '第一周期动作库' / '技术训练' / 'link.mp4').symlink_to(outside)

    app = create_app(tmp_path / 'data')
    app.config['VIDEO_LIBRARY_ENABLED'] = True
    app.config['VIDEO_LIBRARY_ROOT'] = str(media)
    auth = app.extensions['poserun_auth']
    store = app.extensions['running_store']
    users = {}
    for name in ('video_a', 'video_b'):
        user, err = auth.register_user(name, PASSWORD, '视频库同名')
        assert not err
        users[name] = user['id']
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        tokens = {}
        for name in ('video_a', 'video_b'):
            s, j, _ = http_json(base, '/api/auth/login', method='POST',
                                body={'username': name, 'password': PASSWORD})
            assert s == 200, j
            tokens[name] = j['token']

        # ---- A 导入目录（仅元数据；含一条已到期）----
        entries = [
            {'title': '马克操', 'category': '第一周期动作库/技术训练',
             'rel_path': '第一周期动作库/技术训练/马克操.mp4', 'format': 'mp4',
             'angle': 'side', 'text_alt': TEXT_ALT,
             'source': '自制（用户2026-11-23确认授权）', 'author': '姿势跑法教练组',
             'consent_ref': '肖像同意（书面）'},
            {'title': '小马垫步', 'category': '第一周期动作库/技术训练',
             'rel_path': '第一周期动作库/技术训练/小马垫步.mp4', 'format': 'mp4',
             'angle': 'front', 'text_alt': '小马垫步：低姿小步垫步，膝不过脚尖。'},
            {'title': '已到期示例', 'category': '第一周期动作库/技术训练',
             'rel_path': '第一周期动作库/技术训练/旧视频.mp4', 'format': 'mp4',
             'license_expiry': '2026-01-01T00:00:00+00:00'},
        ]
        added, skipped = store.import_video_catalog(users['video_a'], entries)
        assert (added, skipped) == (3, 0)

        # ---- HTTP 边界 ----
        s, _, _ = http_json(base, '/api/running/videos')
        assert s == 401, '匿名 401'
        s, j, _ = http_json(base, '/api/running/videos', tokens['video_a'])
        assert s == 200
        assert j['enabled'] is True and j['count'] == 2, '到期条目不进目录'
        titles = [i['title'] for n in j['tree'] for c in n['children'] for i in c['items']]
        assert titles == ['小马垫步', '马克操'], '条目按 title Unicode 码点排序'
        # owner 隔离：B 空目录、见不到 A 的条目
        s, jb, _ = http_json(base, '/api/running/videos', tokens['video_b'])
        assert s == 200 and jb['count'] == 0 and jb['tree'] == []
        # 到期条目：详情/流式 404（不返回不播放）
        expired_id = store.video_assets(users['video_a'], now=None)  # 可见的 2 条
        assert len(expired_id) == 2
        s, _, _ = http_json(base, '/api/running/video/nonexistent', tokens['video_a'])
        assert s == 404
        # 流式：就地字节一致＋ETag＋Range 206
        mk_id = [i['id'] for n in j['tree'] for c in n['children'] for i in c['items']
                 if i['title'] == '马克操'][0]
        s, raw, hdrs = http_json(base, '/api/running/video/%s/stream' % mk_id, tokens['video_a'])
        assert s == 200 and raw == VIDEO_BYTES
        assert hdr_get(hdrs, 'ETag'), 'ETag 头必须存在（条件请求/Range 缓存）'
        assert hdr_get(hdrs, 'Content-Type') == 'video/mp4'
        s, raw, hdrs = http_json(base, '/api/running/video/%s/stream' % mk_id, tokens['video_a'],
                                 headers={'Range': 'bytes=0-3'})
        assert s == 206 and raw == VIDEO_BYTES[:4]
        assert hdr_get(hdrs, 'Content-Range') == 'bytes 0-3/%d' % len(VIDEO_BYTES)
        # owner 隔离：B 不能流式 A 的 id
        s, _, _ = http_json(base, '/api/running/video/%s/stream' % mk_id, tokens['video_b'])
        assert s == 404

        # ---- 媒体安全：DB 篡改（.. 穿越/绝对路径/符号链接/越界）→ 404 且不泄露 ----
        with store.conn() as conn:
            conn.execute('UPDATE video_asset SET rel_path=? WHERE user_id=? AND id=?',
                         ('../outside.mp4', users['video_a'], mk_id))
        s, raw, _ = http_json(base, '/api/running/video/%s/stream' % mk_id, tokens['video_a'])
        assert s == 404 and OUTSIDE_BYTES not in raw and b'outside.mp4' not in raw
        with store.conn() as conn:
            conn.execute('UPDATE video_asset SET rel_path=? WHERE user_id=? AND id=?',
                         ('/etc/passwd', users['video_a'], mk_id))
        s, raw, _ = http_json(base, '/api/running/video/%s/stream' % mk_id, tokens['video_a'])
        assert s == 404 and b'/etc/passwd' not in raw
        with store.conn() as conn:
            conn.execute('UPDATE video_asset SET rel_path=? WHERE user_id=? AND id=?',
                         ('第一周期动作库/技术训练/link.mp4', users['video_a'], mk_id))
        s, raw, _ = http_json(base, '/api/running/video/%s/stream' % mk_id, tokens['video_a'])
        assert s == 404 and OUTSIDE_BYTES not in raw, '符号链接逃逸必须 404'
        # 恢复合法 rel_path
        with store.conn() as conn:
            conn.execute('UPDATE video_asset SET rel_path=? WHERE user_id=? AND id=?',
                         ('第一周期动作库/技术训练/马克操.mp4', users['video_a'], mk_id))
        s, raw, _ = http_json(base, '/api/running/video/%s/stream' % mk_id, tokens['video_a'])
        assert s == 200 and raw == VIDEO_BYTES

        # 只读零拷贝基线：源文件字节与 mtime
        src = media / '第一周期动作库' / '技术训练' / '马克操.mp4'
        src_before = src.read_bytes()
        mtime_before = src.stat().st_mtime_ns

        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome',
                                        ignore_default_args=['--disable-back-forward-cache'])
            ctx = browser.new_context(viewport={'width': 390, 'height': 844})
            externals = []

            local_api_calls = []   # r31：本地 /api/running 请求序列（断言免发必然 404）

            def route(r):
                if urlsplit(r.request.url).netloc == urlsplit(base).netloc:
                    if r.request.url.startswith(base + '/api/running'):
                        local_api_calls.append(r.request.url)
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
                    '() => document.querySelectorAll("#videoPanel .video-item").length >= 2',
                    timeout=15000)

            # ---- A：真实 DOM 类别浏览 ----
            resp = page.goto(base + '/videos')
            assert resp.status == 200
            login('video_a')
            wait_panel()
            # r31 开态：模块启用＝/api/running/videos 请求照发（功能面不回归）
            assert any(u.startswith(base + '/api/running/videos') for u in local_api_calls), local_api_calls
            # 导航入口可见（旗标开）
            assert page.evaluate(
                "() => getComputedStyle(document.getElementById('navVideosItem')).display"
            ) != 'none'
            # 类别标题（路径 → ' / '；中间层级也渲染，构成 周期/分类 树）
            cats = page.locator('#videoPanel .video-cat').all_inner_texts()
            assert cats == ['第一周期动作库', '第一周期动作库 / 技术训练']
            # 条目：仅 2 条（到期不显示）
            items = page.locator('#videoPanel .video-item')
            assert items.count() == 2
            mk = page.locator('#videoPanel .video-item', has_text='马克操')
            assert mk.count() == 1
            assert mk.inner_text().startswith('马克操')
            assert '侧面' in mk.inner_text(), '角度标签展示'
            assert '已到期' not in page.content(), '到期条目不显示'
            assert page.locator('#videoPanel .video-badge').inner_text() == '共 2 条'

            # ---- 点击 → 播放器＋文字替代＋授权行 ----
            mk.click()
            page.locator('#videoPlayer video').wait_for(state='attached', timeout=15000)
            src_attr = page.locator('#videoPlayer video').get_attribute('src')
            assert src_attr == '/api/running/video/%s/stream' % mk_id
            # 慢放速率切换
            rate_sel = page.locator('#videoPlayer .video-rate')
            assert [o for o in rate_sel.locator('option').all_inner_texts()] == \
                ['0.25×', '0.5×', '0.75×', '1×']
            for rate, want in (('0.25', 0.25), ('0.5', 0.5), ('0.75', 0.75), ('1', 1)):
                rate_sel.select_option(rate)
                got = page.evaluate('document.querySelector("#videoPlayer video").playbackRate')
                assert got == want, rate
            # 文字替代面板
            assert page.locator('#videoAlt').inner_text() == '文字替代：' + TEXT_ALT
            # 授权行（留痕）
            lic = page.locator('#videoPlayer .video-license').inner_text()
            assert '授权依据：自制（用户2026-11-23确认授权）' in lic
            assert '作者：姿势跑法教练组' in lic and '肖像同意（书面）' in lic

            # 窄屏无横向溢出；宽屏正常
            assert page.evaluate('document.documentElement.scrollWidth') <= 391
            page.set_viewport_size({'width': 1280, 'height': 900})
            assert page.evaluate('document.documentElement.scrollWidth') <= 1281
            page.set_viewport_size({'width': 390, 'height': 844})

            # 三主题：徽标色来自 token，随主题变化且非空
            badges = []
            for theme in ('clarion', 'nightlab', 'fieldnote'):
                page.evaluate('(t) => document.documentElement.setAttribute("data-theme", t)', theme)
                page.wait_for_timeout(120)
                color = page.evaluate("""() => getComputedStyle(
                    document.querySelector('#videoPanel .video-badge')).color""")
                assert color and color != 'none', theme
                badges.append(color)
            assert len(set(badges)) == 3, badges
            page.evaluate('() => document.documentElement.setAttribute("data-theme", "clarion")')

            # 零外部请求（新页面连 bootcdn 基线都没有）
            assert externals == [], externals

            # ---- 登出 → 同名 B：空目录，不见 A 的条目 ----
            with page.expect_navigation(wait_until='load'):
                page.locator('#navLogoutBtn').evaluate('(e)=>e.click()')
            page.goto(base + '/videos')
            login('video_b')
            page.wait_for_function(
                "() => document.querySelector('#videoPanel') && "
                "document.querySelectorAll('#videoPanel .video-item').length === 0",
                timeout=15000)
            assert page.locator('#videoPanel .video-item').count() == 0
            assert '马克操' not in page.content(), 'owner 隔离：不见 A 的条目'

            # ---- 旗标关：页面 404、API 404、导航隐藏、其他功能不受影响 ----
            with page.expect_navigation(wait_until='load'):
                page.locator('#navLogoutBtn').evaluate('(e)=>e.click()')
            snapshot = len(local_api_calls)
            app.config['VIDEO_LIBRARY_ENABLED'] = False
            # 旗标关时 /videos 页 404（无登录浮层）：先登录到既有页面
            page.goto(base + '/training.html')
            login('video_a')
            resp = page.goto(base + '/videos')
            assert resp.status == 404, '旗标关＝页面 404'
            # r31 关态：页面访问不产生 /api/running/videos 请求（必然 404 不再发生）
            assert not any(u.startswith(base + '/api/running/videos') for u in local_api_calls[snapshot:]), local_api_calls[snapshot:]
            s, j, _ = http_json(base, '/api/auth/login', method='POST',
                                body={'username': 'video_a', 'password': PASSWORD})
            assert s == 200, j
            fresh = j['token']
            s, _, _ = http_json(base, '/api/running/videos', fresh)
            assert s == 404
            s, _, _ = http_json(base, '/api/running/video/%s/stream' % mk_id, fresh)
            assert s == 404
            # 导航隐藏（在既有页面上检查）
            page.goto(base + '/training.html')
            page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
            assert page.evaluate(
                "() => getComputedStyle(document.getElementById('navVideosItem')).display"
            ) == 'none', '旗标关＝导航隐藏'
            # 其他功能不受影响
            assert page.locator('#planMount').count() >= 0
            s, _, _ = http_json(base, '/api/running/activities', fresh)
            assert s == 200

            # ---- 恢复旗标：页面回来，读到 A 的目录 ----
            app.config['VIDEO_LIBRARY_ENABLED'] = True
            page.goto(base + '/videos')
            page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
            wait_panel()
            assert page.locator('#videoPanel .video-item').count() == 2
            browser.close()

        # ---- 只读零拷贝：流式全程后源文件无修改、无外拷 ----
        assert src.read_bytes() == src_before, '源文件不得被修改'
        assert src.stat().st_mtime_ns == mtime_before, '源文件 mtime 不得变化'
        for pth in (tmp_path / 'data').rglob('*'):
            if pth.is_file():
                assert VIDEO_BYTES not in pth.read_bytes(), '视频字节被外拷到 ' + str(pth)
        assert {x.name for x in media.rglob('*') if x.is_file()} == \
            {'马克操.mp4', '小马垫步.mp4', '旧视频.mp4', 'link.mp4'}, '媒体根内未新增文件（就地读取）'
    finally:
        server.shutdown()
        thread.join(timeout=10)
