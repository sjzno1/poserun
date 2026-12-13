"""r44：gear/manual/journal 三件套共用的「会话恢复完成」等待契约（测试侧）。AGPL-3.0

根因见 round-44b/evidence/root-cause.md（含 evidence/probe-goback.log 实测）。要点：

1) 这三条用例都用 `ignore_default_args=['--disable-back-forward-cache']` 启动浏览器 ——
   该参数是**移除** Playwright 默认的禁用开关，所以 bfcache 是开着的。于是 go_back() 有两种
   实测行为（见 probe-goback.log）：
     · bfcache 复活：不发任何请求，DOM 是离开页面那一刻的快照（探针里 0.11s 即 complete）；
     · 真导航（快照被丢弃时）：文档 load 之后还要跑完整鉴权链
       /api/auth/me（static/common.js:669）→ /api/running/dashboard（:356）→ onAuthReady（:386）
       → 页面自己的列表请求，串行 3–5 段 round-trip 才翻 #xxxEmpty 的 hidden。
   旧用例在 go_back()/reload() 返回后立刻 expect(...).to_be_visible()（默认 5000ms），
   真导航模式下撞负载越预算 → 节点存在但仍 hidden → 红。

2) 更严重：renderX() 第一件事是 list.replaceChildren()（running/gear.html:169 等），
   所以「还没渲染」与「渲染后确认为空」在 DOM 上不可区分，
   expect(...).to_have_count(0) 会在未渲染时空洞通过 —— 跨用户隔离的承重断言失效。

因此这里等「正确的因」：本页在本次会话里的渲染确实落地过。判据是产品既有可观测状态的合取——
遮罩已隐藏（common.js:343）＋ nav 用户名已回填（common.js:346，即 /api/auth/me 已落地）
＋ token 仍在（common.js:357 守卫的前提）＋ 本页列表节点已渲染（空态显示 或 列表有子节点）。
最后一条在两种 bfcache 模式下都成立（快照本身就是渲染完成后的 DOM），故不会把「无请求的
复活」误判成超时。不加大 timeout、不 sleep、不轮询、不改断言方向、不动产品代码。

注意：不能用 page.expect_response 等数据响应 —— bfcache 复活时压根不发请求（本片第一版
就这么写，实测在 go_back 处 15s 超时，见 evidence/dev-3tests-candidate.log 与探针日志）。
也不要用 nav 用户名做身份判据：这三条用例故意把两个账号注册成同名（'同名跑者'），
名字无法区分用户；身份正确性由各用例自己的数据断言（0 条 / 私密串不出现）来判。
"""

# 等待上限，沿用仓内既有惯例区间（tests/browser/test_load_isolation.py:145 用 15000，
# tests/browser/test_browser_ai_killswitch.py:124 用 30000）。取 30000 的依据是实测恢复耗时分布：
# 静默带 loadavg≈1.8 时整链 3–5 段串行 round-trip 约 4s 落地（evidence/probe-persisted.log），
# 人工压到 loadavg 8–11 时同一条链 >15s 仍未落地（evidence/counter1b-pair*-candidate.log 的
# 6 次 15000ms 超时）。上限要盖住被测链的最慢合法落地，而不是靠它蒙过负载 —— 承重的是
# wait_for_function 的条件本身；条件不成立时再久也是红。
GATE_TIMEOUT_MS = 30000

RESTORED_JS = """(cfg) => {
  const overlay = document.getElementById('authOverlay');
  const navUser = document.getElementById('navUserName');
  if (!overlay || !navUser) return false;                       // shell 还没建好
  if (getComputedStyle(overlay).display !== 'none') return false;  // common.js:343
  if (navUser.textContent.trim() === '') return false;             // common.js:346
  if (!localStorage.getItem('poserun_token')) return false;        // common.js:357 守卫前提
  const empty = document.querySelector(cfg.emptySel);
  const list = document.querySelector(cfg.listSel);
  if (!empty || !list) return false;
  return !empty.hidden || list.children.length > 0;                // renderX() 跑过
}"""


def wait_restore(page, action, nodes):
    """执行 action()（go_back／reload／登录提交），然后等本页渲染落地。

    nodes = (空态节点选择器, 列表节点选择器)，取各页自己的那对，例如 ('#gearEmpty', '#gearList')。
    """
    empty_sel, list_sel = nodes
    action()
    # 高载下 go_back() 可能先返回、导航随后才提交；不先等 load，下面的谓词会在上一页
    # （总览）文档上求值 —— 目标节点不存在 → 白等一整个预算（evidence/counter1-*.log 实证）。
    page.wait_for_load_state('load')
    page.wait_for_function(RESTORED_JS, arg={'emptySel': empty_sel, 'listSel': list_sel},
                           timeout=GATE_TIMEOUT_MS)


def login_restored(page, name, password, nodes):
    """登录：保留仓内惯例（expect_navigation(load) 包住 #loginBtn 点击），再等本页回填。"""
    page.locator('#loginUsername').fill(name)
    page.locator('#loginPassword').fill(password)

    def submit():
        with page.expect_navigation(wait_until='load'):
            page.locator('#loginBtn').click()

    wait_restore(page, submit, nodes)
