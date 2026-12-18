"""r46：能力面真话——/api/health 的 flags 运行态视图守卫。

规格（工单 §2）：
- 映射表由代码推导（扫产品源码的 env 读取点 ＋ release_info 声明块注释），本文件里的
  具体名字只作**断言靶子**，不是第二份清单；新增旗标不需要改这里。
- 每个 ``gated-*`` 声明必须解析到一个真实存在、且代码确实用作开关的 env 名（防改名再漂）。
- 视图只输出布尔与变量名，任何非开关 env 的值（含凭证）都不得出现在输出里。
- 反向旗标（急停/关停类）按功能语义给 effective，不许当成「env=1 即开」。

本文件绝不在收集期 import app（同 test_release_2300_capability.py 的约束）；
真实端点断言走子进程探针 r46_health_probe.py。
"""
import json
import os
import subprocess
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_TREE = os.path.dirname(os.path.dirname(_HERE))
PROBE = os.path.join(_HERE, 'r46_health_probe.py')

if _TREE not in sys.path:
    sys.path.insert(0, _TREE)

import release_info  # noqa: E402
from running import flag_truth as ft  # noqa: E402


@pytest.fixture(scope='module')
def inventory():
    return ft.scan_switches(_TREE)


@pytest.fixture(scope='module')
def claims():
    return ft.parse_capability_claims(_TREE)


def _view(environ, config=None, presented=None):
    return ft.build_flag_view(release_info.CAPABILITIES,
                              inventory=ft.scan_switches(_TREE),
                              claims=ft.parse_capability_claims(_TREE),
                              environ=environ, config=config or {}, presented=presented)


def test_inventory_covers_every_enabled_suffix_read(inventory):
    """源码里凡是被当作 ``== '1'`` 判定的 ``*_ENABLED`` 变量都必须在清单内。

    这是「不手抄清单」的正面证据：靶子来自源码本身（正则扫文本），清单来自 AST。
    """
    import re
    text = []
    for path in ft.source_files(_TREE):
        body = ft.read_source(path)
        assert body is not None, '扫描面混入不可读文件（应被过滤/兜底）: %s' % path
        text.append(body)
    reads = set(re.findall(r"os\.(?:environ\.get|getenv)\('([A-Z][A-Z0-9_]*_ENABLED)'\)\s*==\s*'1'",
                           '\n'.join(text)))
    assert reads, '源码扫描没抓到任何 *_ENABLED 读取，正则或扫描面失效'
    missing = sorted(reads - set(inventory))
    assert not missing, '开关读取点未进清单（扫描面漏文件？）: %s' % missing


def test_credential_named_envs_never_enter_inventory(inventory):
    assert not [name for name in inventory
                if ft._CREDENTIAL_NAME_RE.search(name)], sorted(inventory)


# AppleDouble 资源叉真身（r47 票 A 镜像内实测：163B，头 16 字节 "Mac OS X"，非 UTF-8）。
APPLEDOUBLE = b'\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X\x00\x00\x00\x00\x00\xa3\xa4\xa5'


def test_scan_survives_appledouble_and_undecodable_source(tmp_path):
    """r48 回归门（r47 票 A 的镜像级 /api/health 500）：扫描目录里的杂散文件不许打穿视图。

    fixture 三份垃圾，各自只被一条防线挡住——少任一条本测试即红：
    - ``._bar.py``：AppleDouble 真身（非 UTF-8）→ 名字过滤与解码兜底同时命中
    - ``._decodable.py``：名字是垃圾但内容可解码 → 只有**名字过滤**能挡住
    - ``broken.py``：普通名但非 UTF-8 → 只有**解码兜底**能挡住
    期望：健康开关照常入清单；三份垃圾里的开关一律缺席，对应能力落 unknown（unresolved／n/a）。
    """
    (tmp_path / 'ok.py').write_text(
        "import os\nA = os.environ.get('FOO_SWITCH_ENABLED') == '1'\n", encoding='utf-8')
    (tmp_path / '._bar.py').write_bytes(APPLEDOUBLE)
    (tmp_path / '._decodable.py').write_bytes(
        b"import os\nB = os.environ.get('BAR2_SWITCH_ENABLED') == '1'\n")
    (tmp_path / 'broken.py').write_bytes(
        b"import os\nC = os.environ.get('BAZ_SWITCH_ENABLED') == '1'  # \xff\xfe\xa3\n")
    (tmp_path / '.DS_Store').write_bytes(APPLEDOUBLE)
    (tmp_path / 'release_info.py').write_text(
        'CAPABILITIES = {\n'
        "    # FOO_SWITCH_ENABLED gates it\n    'foo': 'gated-default-off',\n"
        "    # BAR_SWITCH_ENABLED gates it\n    'bar': 'gated-default-off',\n"
        "    # BAR2_SWITCH_ENABLED gates it\n    'bar2': 'gated-default-off',\n"
        "    # BAZ_SWITCH_ENABLED gates it\n    'baz': 'gated-default-off',\n"
        '}\n', encoding='utf-8')
    assert ft.is_scannable(tmp_path / 'running' / '__MACOSX' / 'x.py') is False
    assert ft.is_scannable(tmp_path / 'ok.py') is True
    assert ft.read_source(tmp_path / '._bar.py') is None
    assert ft.read_source(tmp_path / 'broken.py') is None
    inventory = ft.scan_switches(tmp_path)
    assert sorted(inventory) == ['FOO_SWITCH_ENABLED'], sorted(inventory)
    view = ft.build_flag_view(
        {cap: 'gated-default-off' for cap in ('foo', 'bar', 'bar2', 'baz')},
        inventory=inventory, claims=ft.parse_capability_claims(tmp_path),
        environ={}, config={})
    assert view['by_capability']['foo']['source'] == 'env'
    assert view['by_capability']['foo']['effective'] == 'off'
    assert view['by_capability']['foo']['env'] == ['FOO_SWITCH_ENABLED']
    for cap in ('bar', 'bar2', 'baz'):   # 不可读＝unknown，而不是整端点 500
        assert view['by_capability'][cap]['source'] == 'unresolved', cap
        assert view['by_capability'][cap]['effective'] == 'n/a', cap
    assert view['summary']['unresolved_gated'] == ['bar', 'bar2', 'baz']
    assert view['summary']['distorted'] == 0


def test_view_survives_unreadable_declaration_file_and_missing_root(tmp_path):
    """声明文件本身读不出来（或扫描根不存在）时：视图必须仍完整产出，不许抛。"""
    (tmp_path / 'release_info.py').write_bytes(b'CAPABILITIES = \xff\xfe undecodable\n')
    assert ft.parse_capability_claims(tmp_path) == {}
    assert ft.scan_switches(tmp_path) == {}
    missing = '/definitely-not-a-poseRun-tree-r48'
    view = ft.build_flag_view(release_info.CAPABILITIES,
                              inventory=ft.scan_switches(missing),
                              claims=ft.parse_capability_claims(missing),
                              environ={}, config={})
    assert view['summary']['capabilities'] == len(release_info.CAPABILITIES) == 45
    assert view['summary']['unresolved_gated'] and view['summary']['distorted'] == 0


def test_every_gated_capability_resolves_to_a_real_switch(inventory, claims):
    """工单 §2 硬要求：每个 gated-* 项解析到一个真实存在的开关名或代码常量。"""
    view = ft.build_flag_view(release_info.CAPABILITIES, inventory=inventory, claims=claims,
                              environ={}, config={})
    assert view['summary']['unresolved_gated'] == []
    assert view['summary']['unclassified_values'] == []
    gated = [cap for cap, value in release_info.CAPABILITIES.items()
             if isinstance(value, str) and value.startswith('gated')]
    assert len(gated) >= 20, '门控项数量骤降说明分类规则失效: %d' % len(gated)
    for cap in gated:
        item = view['by_capability'][cap]
        assert item['source'] == 'env', '%s 未解析到开关: %s' % (cap, item)
        assert len(item['env']) == 1, '%s 开关不唯一: %s' % (cap, item['env'])
        name = item['env'][0]
        assert name in inventory, '%s 指向不存在的开关 %s' % (cap, name)
        assert item['effective'] == 'off', '空 env 下 %s 应为 off: %s' % (cap, item)


def test_comment_switch_names_are_not_stale(claims, inventory):
    """声明块注释里写出的 ``*_ENABLED``/``*_DISABLED`` 必须真存在（改名即红，防二次失真）。"""
    stale = []
    for cap, claim in claims.items():
        for token in claim['comment_envs']:
            if token.endswith(('_ENABLED', '_DISABLED')) and token not in inventory:
                stale.append('%s→%s' % (cap, token))
    assert not stale, 'release_info 注释指向已改名/已删除的开关: %s' % stale


def test_effective_follows_environment_not_declaration():
    """现网失真类的正面修：声明照旧 gated-default-off，flags 必须说 on。"""
    view = _view({'SHARE_CARD_ENABLED': '1'})
    item = view['by_capability']['share_card']
    assert item['declared'] == 'gated-default-off'
    assert item['effective'] == 'on'
    assert item['env'] == ['SHARE_CARD_ENABLED']
    assert view['mismatch'] == ['share_card']
    assert view['distorted'] == ['share_card']
    off = _view({})
    assert off['by_capability']['share_card']['effective'] == 'off'
    assert off['mismatch'] == []


def test_dynamic_presented_caps_do_not_count_as_distortion():
    """coach_focus／fit_crc_tolerant 表上已随旗标改口 enabled：记 presented，不计失真。"""
    declared = release_info.CAPABILITIES
    assert declared['coach_focus'] == 'gated-default-off'
    presented = dict(declared, coach_focus='enabled')
    view = _view({'COACH_RULES_ENABLED': '1'}, presented=presented)
    item = view['by_capability']['coach_focus']
    assert item['effective'] == 'on' and item['presented'] == 'enabled'
    assert 'coach_focus' in view['mismatch'] and 'coach_focus' not in view['distorted']


def test_inverted_flags_use_feature_semantics():
    """急停/关停类（POSE_AI_DISABLED）不满足「env=1 即 on」的正向映射。"""
    unset = _view({})
    on = _view({'POSE_AI_DISABLED': '1'})
    assert unset['by_capability']['ai_emergency_stop']['effective'] == 'off'
    assert on['by_capability']['ai_emergency_stop']['effective'] == 'on'
    assert on['by_capability']['ai_emergency_stop']['polarity'] == 'disable-when-on'
    assert on['by_env']['POSE_AI_DISABLED']['polarity'] == 'disable-when-on'
    assert on['by_env']['POSE_AI_DISABLED']['default_on'] is False
    # 急停开着不等于 AI 开着：能力侧语义必须由 polarity 字段自证。
    assert 'POSE_AI_DISABLED' not in json.dumps(unset['by_capability']['ai_emergency_stop']['env']) \
        or on['by_capability']['ai_emergency_stop']['polarity'] == 'disable-when-on'


def test_value_flag_on_value_comes_from_code_domain():
    """取值门（POSERUN_PRIMARY_GATE=persistent）：默认态关，命中取值才开。"""
    default = _view({})
    conservative = _view({'POSERUN_PRIMARY_GATE': 'conservative'})
    persistent = _view({'POSERUN_PRIMARY_GATE': 'persistent'})
    assert default['by_capability']['primary_gate_persistent']['effective'] == 'off'
    assert conservative['by_capability']['primary_gate_persistent']['effective'] == 'off'
    item = persistent['by_capability']['primary_gate_persistent']
    assert item['effective'] == 'on' and item['on_value'] == 'persistent'
    assert persistent['mismatch'] == ['primary_gate_persistent']
    # 取值门在 by_env 侧不许冒充 on/off（它的域里连默认值都是合法取值）。
    entry = default['by_env']['POSERUN_PRIMARY_GATE']
    assert entry['effective'] == 'n/a' and entry['polarity'] == 'value-switch'
    assert entry['values'] == ['conservative', 'persistent']
    assert 'default_on' not in entry
    assert persistent['by_env']['POSERUN_PRIMARY_GATE']['effective'] == 'n/a'


def test_default_on_switch_is_reported_as_on(inventory):
    """有默认为真的旗标（FIELD_ENCRYPTION_USE_KEYRING 默认 '1'）不得被读成关。"""
    assert inventory['FIELD_ENCRYPTION_USE_KEYRING']['default'] == '1'
    view = _view({})
    assert view['by_env']['FIELD_ENCRYPTION_USE_KEYRING']['default_on'] is True
    assert view['by_env']['FIELD_ENCRYPTION_USE_KEYRING']['effective'] == 'on'


def test_bare_bool_claims_ride_their_real_switch():
    """裸布尔项与 env 混表的修法：声明 True 但现网 env 关着时，effective 必须说 off。"""
    off = _view({})
    for cap, name in (('garmin_zip_import', 'GARMIN_ZIP_IMPORT_ENABLED'),
                      ('video_library', 'VIDEO_LIBRARY_ENABLED'),
                      ('nutrition', 'NUTRITION_ENABLED')):
        assert release_info.CAPABILITIES[cap] is True
        assert off['by_capability'][cap]['source'] == 'env'
        assert off['by_capability'][cap]['effective'] == 'off'
        assert off['by_capability'][cap]['env'] == [name]
    on = _view({'NUTRITION_ENABLED': '1'})
    assert on['by_capability']['nutrition']['effective'] == 'on'


def test_constant_claims_have_no_fake_switch():
    """真常量口径（未评分二维／验证状态）不许被硬塞一个 env 门。"""
    view = _view({})
    for cap, source in (('target_selection_supported', 'code-constant'),
                        ('scoring_validated', 'code-constant'),
                        ('measurement_revision', 'declaration-label'),
                        ('form_ab_shadow', 'offline-tool'),
                        ('session_logout', 'no-switch')):
        item = view['by_capability'][cap]
        assert item['source'] == source, '%s → %s' % (cap, item)
        assert 'env' not in item or not item['env']


def test_view_emits_only_booleans_and_names_and_leaks_no_env_values():
    """红线：只输出布尔与变量名。非开关 env 的值（含凭证/路径/URL）一律不得出现在输出里。"""
    canaries = {
        'WEBHOOK_ENDPOINT': 'https://canary-host.invalid/webhook-path-xyz',
        'WEBHOOK_SECRET': 'canary-secret-value-9f3a',
        'GARMIN_KEY_SECRET': 'canary-garmin-key-77aa',
        'ADMIN_PASSWORD': 'canary-admin-password-21',
        'VIDEO_LIBRARY_ROOT': '/canary/mount/root',
        'GARMIN_API_BASE_URL': 'https://canary-garmin.invalid',
        'POSERUN_DATA_DIR': '/canary/data/dir',
    }
    environ = dict(canaries, SHARE_CARD_ENABLED='1')
    view = _view(environ, config=dict(environ))
    blob = json.dumps(view, ensure_ascii=False)
    for value in canaries.values():
        assert value not in blob, '视图泄露 env 值: %s' % value
    for item in view['by_capability'].values():
        assert item['effective'] in ('on', 'off', 'n/a')
        for name in item.get('env', []) + item.get('related_env', []):
            assert name.isupper(), '非变量名混入: %s' % name
    for entry in view['by_env'].values():
        assert set(entry) <= {'effective', 'polarity', 'default_on', 'owners', 'values'}
        assert entry['effective'] in ('on', 'off', 'n/a')
        if entry['polarity'] == 'value-switch':
            assert 'default_on' not in entry and entry['effective'] == 'n/a'
        else:
            assert isinstance(entry['default_on'], bool)


def test_build_does_not_mutate_static_declaration():
    """运行态视图不得回写设计口径（r41 同一红线：单一事实源）。"""
    before = dict(release_info.CAPABILITIES)
    _view({'SHARE_CARD_ENABLED': '1', 'COACH_RULES_ENABLED': '1'})
    assert release_info.CAPABILITIES == before


def test_prod_shaped_environment_reports_the_twelve_distortions():
    """现网 12 项失真的可复算靶子（env 取自 2310 create-body，仅开关名与布尔）。

    证据文件缺失（例如在别的机器上跑）时跳过，不伪造结论。
    """
    source = '/opt/data/ops/poserun-2310-cutover/create-body.json'
    if not os.path.exists(source):
        pytest.skip('现网 env 证据不在本机: %s' % source)
    env = dict(e.split('=', 1) for e in json.load(open(source)).get('Env', []) if '=' in e)
    declared = release_info.CAPABILITIES
    view = _view(env, presented=dict(
        declared,
        fit_crc_tolerant=('enabled' if env.get('FIT_CRC_TOLERANT_IMPORT_ENABLED') == '1'
                          else 'gated-default-off'),
        coach_focus=('enabled' if env.get('COACH_RULES_ENABLED') == '1'
                     else 'gated-default-off')))
    assert view['summary']['distorted'] == len(view['distorted']) == 12
    assert 'weekly_paired_pace' not in view['distorted'], \
        '周报开≠均配开：WEEKLY_PAIRED_PACE_ENABLED 未设时必须判 off'
    for cap in view['distorted']:
        assert view['by_capability'][cap]['declared'] == 'gated-default-off'
        assert view['by_capability'][cap]['effective'] == 'on'
    for cap in ('field_encryption', 'lap_hygiene', 'page_pref_owner_hint'):
        assert view['by_capability'][cap]['effective'] == 'off', cap


@pytest.fixture(scope='module')
def probe_out():
    """真实 app 子进程探针跑一次，两个端点断言共用（探针本身要 ~40s，别跑两遍）。"""
    result = subprocess.run(
        [sys.executable, PROBE, _TREE, '0'], capture_output=True, text=True, timeout=600)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    out = json.loads(result.stdout.splitlines()[-1])
    assert out['ok'] is True, out
    return out


def test_real_health_endpoint_serves_flags_without_touching_capabilities_bytes(probe_out):
    """端点面（子进程真实 app）：capabilities 对象字节仍＝2.31.0 钉值，flags 随 env 改口。"""
    out = probe_out
    assert out['caps_sha_stable'] is True, out
    assert out['flags_present'] is True
    assert out['caps_key_count'] == 45 and out['version_stable'] is True
    # 关态：声明与运行态一致（无失真）；开态：声明不动，flags 说 on。
    assert out['off_share_card'] == 'gated-default-off' and out['off_effective'] == 'off'
    assert out['on_share_card'] == 'gated-default-off' and out['on_effective'] == 'on'
    assert out['on_distorted'] == ['share_card']
    assert out['flag_cap_count'] == out['caps_key_count']
    assert out['leak_free'] is True, '端点输出了非开关 env 值'


def test_real_health_endpoint_survives_junk_scan_tree(probe_out):
    """r48 承重门：扫描根换成只装垃圾（AppleDouble／非 UTF-8）的目录，端点仍须 200。

    r47 票 A 的镜像级 500 就是这条路径炸的（基底遗留 284 个 ``._*``，89 个 ``._*.py`` 被
    ``*.py`` glob 命中）。只读健康面被一个杂散文件打穿＝不可让步的缺陷，故门在**端点**上验，
    不停在单元测试：垃圾根下 45 项能力齐、22 个门控项全部落 unknown（unresolved／n/a）、
    读不出的开关缺席、capabilities 对象字节仍等于发版钉值。
    """
    out = probe_out
    assert out['junk_status'] == 200, out
    assert out['junk_cap_count'] == 45, out
    assert out['junk_declared_gated'] == out['junk_unresolved_gated'] == 22, out
    assert out['junk_switch_count'] == 0, out
    assert out['junk_caps_sha_stable'] is True, out
    assert out['junk_leak_free'] is True, out
