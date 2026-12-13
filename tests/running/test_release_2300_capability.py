"""2.30.0（票 A）：/api/health 能力表对 fit_crc_tolerant 的运行时呈现钉（2.31.0 票 A 顺延）。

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
import re
import subprocess
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_TREE = os.path.dirname(os.path.dirname(_HERE))
PROBE = os.path.join(_HERE, 'r41_health_probe.py')


def test_source_commit_and_static_declaration():
    # 纯 release_info 读取（无副作用导入）。2.31.0 票 A 取舍：版本断言改动态读
    # release_info（文件名属 2.30.0 历史用例，探针 r41_health_probe.py 为其核心资产，
    # 另建新文件只会复制同一子进程启动成本）；SOURCE_COMMIT 只钉「非 HEAD/占位符＋短 sha
    # 形态」，实值顺延在 proof 脚本（r41 段）；键数钉为逐票字面量（计数守卫本就得钉死）。
    sys.path.insert(0, _TREE)
    import release_info
    assert release_info.VERSION  # 非空声明存在（served==declared 由下方探针断言闭合）
    assert re.fullmatch(r'[0-9a-f]{7,40}', release_info.SOURCE_COMMIT)
    assert release_info.SOURCE_COMMIT not in ('HEAD', '', 'unknown')
    assert release_info.CAPABILITIES['fit_crc_tolerant'] == 'gated-default-off'
    assert release_info.CAPABILITIES['advice_ack'] == 'gated-default-off'
    assert len(release_info.CAPABILITIES) == 43  # 基线 42＋本票 1，键集漂移＝越界


def test_health_capability_states_via_isolated_server():
    sys.path.insert(0, _TREE)
    import release_info
    release_version = release_info.VERSION
    port = os.environ.get('R41_PROBE_PORT', '18231')
    r = subprocess.run([sys.executable, PROBE, _TREE, port],
                       capture_output=True, text=True, timeout=180,
                       env=dict(os.environ, TMPDIR='/dev/shm'))
    assert r.returncode == 0, r.stderr[-1500:]
    d = json.loads(r.stdout.strip().splitlines()[-1])
    assert d['coach_off'] == 'gated-default-off'
    assert d['coach_on'] == 'enabled'
    # 关态（生产默认）＝静态声明值；开态＝enabled；关→开→关可逆
    # version 断言动态化（2.31.0 票 A）：钉的是「served==declared」这一非自反事实
    assert d['version_off'] == release_version and d['version_on'] == release_version
    assert d['caps_off'] == 'gated-default-off', d['caps_off']
    assert d['caps_on'] == 'enabled', d['caps_on']
    assert d['caps_back'] == 'gated-default-off', d['caps_back']
    # 仅 42 个键中的这一个随旗标动；其余逐键不变
    assert d['other_caps_equal'] is True
    assert d['n_caps_off'] == 43 and d['n_caps_on'] == 43
    # 动态呈现不回写静态源
    assert d['static_after'] == 'gated-default-off', d['static_after']
