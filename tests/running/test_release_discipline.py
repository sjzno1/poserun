"""发版纪律：提交的产物必须与版本钉同源。

这类断言的共性是——代码没错，错在「离线生成的产物没人重跑」，于是仓库里留下一份
对外说谎的文件，而既有测试恰好看不见它。2.32.1 发版前实测到两例：

- docs/openapi.json 的 info.version 漂在 2.31.2（生成器本身就读 release_info，
  没人重跑而已；test_openapi_spec 只锁路径集合，版本串不在覆盖范围）。
- 镜像里残留已被删除的 app/SHA256SUMS（Dockerfile 的 COPY 层只加不删），由
  Dockerfile 自断言清理层拦住，见 release 提交 542ff44。

所以本文件的原则：凡是「产物 = 由源派生」的东西，都钉一条断言把派生关系锁住，
让漏跑变成门禁红，而不是等下次有人读那份产物时被误导。
"""

import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS_SPEC = REPO_ROOT / 'docs' / 'openapi.json'

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _release_version():
    from release_info import VERSION
    return VERSION


def test_committed_openapi_spec_version_matches_release():
    """已提交的 spec 内嵌版本必须等于 release_info.VERSION。"""
    spec = json.loads(DOCS_SPEC.read_text(encoding='utf-8'))
    assert spec['info']['version'] == _release_version(), (
        'docs/openapi.json 版本陈旧：spec=%r 现役=%r；'
        '跑 python tools/openapi_gen.py 重新生成后再提交'
        % (spec['info']['version'], _release_version())
    )


def test_committed_openapi_spec_is_not_hollow():
    """产物存在且非空壳——否则上一条会因为文件被删/清空而空洞通过。"""
    assert DOCS_SPEC.is_file(), 'docs/openapi.json 不在位，/openapi.json 端点会 503'
    spec = json.loads(DOCS_SPEC.read_text(encoding='utf-8'))
    # 下限与 test_openapi_spec.py 的 runtime_rule_count 口径一致（实测量级 108）。
    assert len(spec.get('paths', {})) >= 100, (
        'docs/openapi.json paths=%d，疑似被空生成覆盖' % len(spec.get('paths', {}))
    )


# —— 以下是 r72 补的两条纪律。共同动机：上一版的「spec 版本钉」只有正向断言，
#    而且只覆盖已知产物；扫描逻辑一旦失效（换目录、改名）它就静默空跑，等于没钉。

GENERATED_WITH_VERSION = ('docs/openapi.json',)   # 内嵌版本字段的产物清单：新增必须登记
_SKIP_DIRS = {'.git', 'node_modules', 'tests', 'static', 'data', 'venv', '.venv'}


def _versioned_artifacts(root):
    """扫已提交 JSON 产物，返回 [(相对路径, info.version)]。"""
    out = []
    for p in sorted(Path(root).rglob('*.json')):
        if _SKIP_DIRS.intersection(p.relative_to(root).parts):
            continue
        try:
            data = json.loads(p.read_text(encoding='utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(data, dict) and isinstance(data.get('info'), dict) and data['info'].get('version'):
            out.append((p.relative_to(root).as_posix(), data['info']['version']))
    return out


def _unpinned_or_drifted(found, version):
    """把判定抽成纯函数，好让反向用例能喂假数据证明它真的会咬合。"""
    unpinned = [f for f, _ in found if f not in GENERATED_WITH_VERSION]
    drifted = [(f, v) for f, v in found if f in GENERATED_WITH_VERSION and v != version]
    return unpinned, drifted


def test_committed_artifacts_with_version_are_pinned():
    """带版本字段的已提交产物必须登记在册，且版本串等于当前版本钉。"""
    found = _versioned_artifacts(REPO_ROOT)
    assert any(f == 'docs/openapi.json' for f, _ in found), \
        '自检失效：连 docs/openapi.json 都没扫到，扫描逻辑或目录布局已变，本条门已成空壳'
    unpinned, drifted = _unpinned_or_drifted(found, _release_version())
    assert not unpinned, '新增带版本字段的产物未纳入版本钉清单：%s（登记进 GENERATED_WITH_VERSION 并在发版时同步）' % (unpinned,)
    assert not drifted, '产物版本漂移：%s' % (drifted,)


def test_version_pin_scan_bites_on_doctored_tree(tmp_path):
    """反向用例：改掉版本串、或塞一个新产物，判定必须报出来。

    没有这条，正向测试在扫描逻辑坏掉时也照样绿——「纪律门形同虚设」正是 r71 实测踩过的形态。
    """
    d = tmp_path / 'docs'
    d.mkdir()
    (d / 'openapi.json').write_text(json.dumps({'info': {'version': '0.0.1'}}), encoding='utf-8')
    (d / 'new-client.json').write_text(json.dumps({'info': {'version': '9.9.9'}}), encoding='utf-8')
    found = _versioned_artifacts(tmp_path)
    unpinned, drifted = _unpinned_or_drifted(found, '2.32.2')
    assert [f for f, _ in drifted] == ['docs/openapi.json'], drifted
    assert unpinned == ['docs/new-client.json'], unpinned
    # 并证明修好之后不再报——否则这条反向用例只是在断言「永远红」
    (d / 'openapi.json').write_text(json.dumps({'info': {'version': '2.32.2'}}), encoding='utf-8')
    _unpinned, drifted_after = _unpinned_or_drifted(_versioned_artifacts(tmp_path), '2.32.2')
    assert drifted_after == [], drifted_after


_NEW_ROW_RE = re.compile(r'\b(store|self)\.add(_manual)?\(')


def _new_row_mouths():
    """穷举生产代码里新建活动行的调用点（webhook 契约的触发面）。"""
    src = REPO_ROOT / 'running'
    sites = []
    for py in sorted(src.rglob('*.py')):
        for lineno, line in enumerate(py.read_text(encoding='utf-8').splitlines(), 1):
            t = line.strip()
            if t.startswith(('#', 'def ')) or not _NEW_ROW_RE.search(t):
                continue
            sites.append((py.relative_to(REPO_ROOT).as_posix(), lineno, t))
    return sites


def test_every_new_row_mouth_forwards_app():
    """每个新建行入口都必须把 app 传下去，否则那条路径静默不外推。

    这是行为合约的静态护栏：r70 修 Garmin worker、r72 补上传与手工补录，
    两次都是「同一缺陷形态换了个入口」——只修已知漏口拦不住下一个，故穷举。
    """
    sites = _new_row_mouths()
    assert len(sites) >= 5, '穷举失效：只找到 %d 个新建行入口，正则或目录已变（本条门成空壳）' % len(sites)
    missing = [(f, n, t) for f, n, t in sites if 'app=' not in t]
    assert not missing, '这些入口新建活动行却没把 app 交给 webhook（用户会收不到通知且无报错）：%s' % (missing,)
