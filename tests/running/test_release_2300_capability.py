"""2.30.0（票 A）：/api/health 能力表对 fit_crc_tolerant 的运行时呈现钉。

规格（票 A 第 3 步）：capability 键 `fit_crc_tolerant` 未设 env＝'gated-default-off'，
仅 FIT_CRC_TOLERANT_IMPORT_ENABLED 严格 '1' 开＝'enabled'；/api/health 表必须能区分
开关态，且动态呈现不得回写 release_info 静态声明（单一事实源）。

实现约束（r41 教训，写死于此）：本文件绝不在收集期 import app 或 chdir——
全量 pytest 共享解释器，模块级 app 导入会毒化 sys.modules/cwd，令既有
calibration/foot_training 与 test_regression 用例出现候选独有假红（2026-12-05
同窗隔离复跑证实：两文件单跑 13/13 全绿）。全部真实入口断言走子进程探针
r41_health_probe.py（独立进程、独立临时数据目录、127.0.0.1 高位端口，
零触碰 8080/现役容器）。
"""
import json
import os
import subprocess
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_TREE = os.path.dirname(os.path.dirname(_HERE))
PROBE = os.path.join(_HERE, 'r41_health_probe.py')


def test_source_commit_and_static_declaration():
    # 纯 release_info 读取（无副作用导入）
    sys.path.insert(0, _TREE)
    import release_info
    assert release_info.VERSION == '2.30.0'
    assert release_info.SOURCE_COMMIT == 'c3bfa4e'  # 实值短 sha（禁 HEAD/占位符）
    assert release_info.SOURCE_COMMIT not in ('HEAD', '', 'unknown')
    assert release_info.CAPABILITIES['fit_crc_tolerant'] == 'gated-default-off'
    assert len(release_info.CAPABILITIES) == 42  # 基线 41＋本票 1，键集漂移＝越界


def test_health_capability_states_via_isolated_server():
    port = os.environ.get('R41_PROBE_PORT', '18231')
    r = subprocess.run([sys.executable, PROBE, _TREE, port],
                       capture_output=True, text=True, timeout=180,
                       env=dict(os.environ, TMPDIR='/dev/shm'))
    assert r.returncode == 0, r.stderr[-1500:]
    d = json.loads(r.stdout.strip().splitlines()[-1])
    # 关态（生产默认）＝静态声明值；开态＝enabled；关→开→关可逆
    assert d['version_off'] == '2.30.0' and d['version_on'] == '2.30.0'
    assert d['caps_off'] == 'gated-default-off', d['caps_off']
    assert d['caps_on'] == 'enabled', d['caps_on']
    assert d['caps_back'] == 'gated-default-off', d['caps_back']
    # 仅 42 个键中的这一个随旗标动；其余逐键不变
    assert d['other_caps_equal'] is True
    assert d['n_caps_off'] == 42 and d['n_caps_on'] == 42
    # 动态呈现不回写静态源
    assert d['static_after'] == 'gated-default-off', d['static_after']
