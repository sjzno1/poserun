"""r49 浏览器门垫片（仓内机制，替代 gate venv site-packages 手工补丁）。AGPL-3.0

背景：tests/browser 的 51 处 launch 全部硬编码 channel='chrome'（G3 契约断言依赖
Chrome-for-Testing 的 UA/version，见 round-43/REPORT.md）。NAS 门容器无 root、
/opt/google/chrome 不存在且不可安装，playwright 驱动解析 channel='chrome' 即失败，
r42c 起靠手改 site-packages 垫片撑绿。site-packages 补丁 pip 升级即丢、仓外不可见、
审计只能靠交卷申报（round-40/43 纪律），本文件把同一语义固化进仓。

作用域：pytest 只在本目录（tests/browser）被选择时加载本 conftest——G1（tests/running）
与 G2（node）完全不经过这里，零污染。

注入点与 r43 已证伪方案的差别（工单 §0）：r43 在 sync_api 层包装 BrowserType.launch、
改写 kwargs，`to_options` 因 channel=None 被剔除，options 字典里 channel 键直接消失，
与 venv 垫片路径（键在、值为 None，且注入发生在 merge 之后消费的同一字典对象上）
不同形，journal/gear 时序被破坏。本垫片挂在 **`browser_type._launch_params` 的入口**：
launch() 里 `options = {**defaults, **to_options(...)}` 之后，协议参数唯一由
`_launch_params(options)` 生成（browser_type.py:166），旧 venv 垫片的改写结果正是
流经这里的同一个 options 字典。对入参字典先做同款改写（channel 键置 None 而非删除、
补 executable_path），再调原函数——字典对象、键存在性、取值与 venv 垫片路径逐字节同形；
除 _launch_params 的返回值外，该字典仅被 launch() 以 `.get("ignore_default_args"/
"env"/"timeout")` 与 `_connect_to_browser_type(self, options, ...)` 消费（后者全仓只读
`traces_dir`，browser.py:266-281），均不受 channel/executable_path 影响。
`_default_launch_options` 在 playwright.py:60 初始化后无任何赋值方（全库 grep 实证），
merge 是恒等拷贝，故入口时序差（在 user_data_dir/port 断言之后）不引入行为差。

语义（与旧垫片一致）：channel=='chrome' 且未显式 executable_path 时回落到
PLAYWRIGHT_BROWSERS_PATH 下已下载的 Chrome-for-Testing 二进制；显式 executable_path
让位；非 chrome 不碰；真实 Chrome 在位（桌面机）或找不到回落二进制时完全不介入。
副作用申明：_launch_params 同时被 launch_persistent_context 消费（browser_type.py:323），
本垫片对该路径同样生效——tests/browser 现零调用，语义上属一致的环境适配。

playwright 升级不丢：若未来版本删改 `_launch_params` 出口，install() 打印 WARNING 后
不介入（G3 会以原生"chrome not found"红出声，不会被静默吞掉）。
"""
import glob
import importlib.util
import os
import re

# —— conftest 遮蔽修正（round-43 apply-conftest-shim 注释记录过同一坑）——
# tests/browser/test_lap_backfill_ui.py:20 与 test_elevation_backfill_ui.py:21 写的是
# `from conftest import fit_with_laps_bytes`；本目录一旦出现 conftest.py，pytest(prepend)
# 会让 sys.modules['conftest'] 落在本文件上，父级 tests/conftest.py 的名字即被遮蔽 →
# 收集 ImportError。此处把父 conftest 的公开名字镜像进本模块命名空间，保持既有解析等价。
# （fixture 注册不受影响：父 conftest 始终按 conftest 链单独注册为 plugin。）
_parent = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "conftest.py")
_spec = importlib.util.spec_from_file_location("_poserun_tests_parent_conftest", _parent)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
_mirror = {k: getattr(_mod, k) for k in dir(_mod)
           if not k.startswith("__") and k not in globals()}
globals().update(_mirror)
del _parent, _spec, _mod, _mirror

MARKER = "_poserun_r49_chrome_fallback"


def _resolve_fallback():
    env = os.environ.get("POSERUN_CHROME_PATH")
    if env:
        return env if os.path.exists(env) else None
    if os.path.exists("/opt/google/chrome/chrome"):
        return None  # 真实 Chrome 在位：保持 channel='chrome' 原生语义
    base = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or os.path.expanduser("~/.cache/ms-playwright")

    def _rev(path):
        m = re.search(r"chromium-(\d+)$", path)
        return int(m.group(1)) if m else -1

    for d in sorted(glob.glob(os.path.join(base, "chromium-*")), key=_rev, reverse=True):
        cand = os.path.join(d, "chrome-linux64", "chrome")
        if os.path.exists(cand):
            return cand
    return None


def install():
    """装垫片；返回回落二进制路径，未介入返回 None。"""
    try:
        from playwright._impl import browser_type as bt
    except ImportError:
        return None  # 本 venv 未装 playwright：非浏览器门，不介入
    if getattr(bt._launch_params, MARKER, False):
        return getattr(bt._launch_params, MARKER + "_path", None)
    fallback = _resolve_fallback()
    if not fallback:
        return None
    orig = bt._launch_params

    def patched(options):
        if options.get("channel") == "chrome" and not options.get("executable_path"):
            options["executable_path"] = fallback
            options["channel"] = None
        return orig(options)

    setattr(patched, MARKER, True)
    setattr(patched, MARKER + "_path", fallback)
    bt._launch_params = patched
    return fallback


install()
