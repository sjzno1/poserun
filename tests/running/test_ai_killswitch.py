"""C.2 AI 能力契约（upgrade-plan-2026 第五节）实例级急停 POSE_AI_DISABLED 契约测试。AGPL-3.0

四态参数化（急停 × 建议旗标）：
- 急停未设（默认 False）＝行为逐字节不变：既有断言全数原样通过（回归即证明零行为变化）；
- 急停开＋建议旗标开＝API/页面 404（急停无条件拒绝）；
- 急停开覆盖 owner 层不可解除：owner 未禁用任何模块（无 disabled_modules 行）
  且建议旗标开，急停仍 404——急停优先级高于一切既有旗标与 owner 偏好，下层不可打开；
- 急停关后恢复：同一 app 实例急停置回 False → 旗标开时 API/页面恢复 200。
另锁死：急停时 dashboard training_advice_enabled=False（总览入口不渲染的接线源）。
"""
import pytest
from flask import Flask, g

from running import register_running
from running.running_store import RunningStore

# 四态：急停 × 建议旗标
STATES = [
    pytest.param(False, False, id='急停关-旗标关'),
    pytest.param(False, True, id='急停关-旗标开'),
    pytest.param(True, False, id='急停开-旗标关'),
    pytest.param(True, True, id='急停开-旗标开'),
]


@pytest.fixture()
def env(tmp_path):
    app = Flask(__name__, static_folder='../../static', static_url_path='')
    app.config['TESTING'] = True
    uid = [None]

    @app.before_request
    def user():
        if uid[0] is not None:
            g.current_user = {'id': uid[0]}

    register_running(app, data_dir=tmp_path)
    app._test_uid = uid
    return app, RunningStore(tmp_path / 'running.db')


def _login(app, uid):
    app._test_uid[0] = uid
    return app.test_client()


@pytest.mark.parametrize('kill, flag', STATES)
def test_killswitch_four_states_api_and_page(env, kill, flag):
    app, _ = env
    app.config['POSE_AI_DISABLED'] = kill
    app.config['TRAINING_ADVICE_ENABLED'] = flag
    c = _login(app, 'u1')
    if kill:
        # 急停开：无条件 404（无论建议旗标）
        assert c.get('/api/running/training-advice').status_code == 404
        assert c.get('/training-advice').status_code == 404
        assert c.get('/api/running/dashboard').get_json()['training_advice_enabled'] is False
    else:
        # 急停未设：行为逐字节不变（既有旗标语义原样）
        if flag:
            assert c.get('/api/running/training-advice').status_code == 200
            assert c.get('/training-advice').status_code == 200
            assert c.get('/api/running/dashboard').get_json()['training_advice_enabled'] is True
        else:
            assert c.get('/api/running/training-advice').status_code == 404
            assert c.get('/training-advice').status_code == 404
            assert c.get('/api/running/dashboard').get_json()['training_advice_enabled'] is False


def test_killswitch_env_default_off_zero_behavior(env):
    """未设置 POSE_AI_DISABLED 环境变量＝默认 False＝零行为变化。"""
    app, _ = env
    assert app.config['POSE_AI_DISABLED'] is False
    app.config['TRAINING_ADVICE_ENABLED'] = True
    c = _login(app, 'u1')
    assert c.get('/api/running/training-advice').status_code == 200
    assert c.get('/training-advice').status_code == 200


def test_killswitch_overrides_owner_layer_not_unlockable(env):
    """急停开＋建议旗标开＋owner 未禁用任何模块（owner 层全开）→ 仍 404。

    急停优先级高于一切既有旗标与 owner 偏好：下层（owner 开关）不可打开急停关闭的 AI 路径。
    """
    app, store = env
    app.config['POSE_AI_DISABLED'] = True
    app.config['TRAINING_ADVICE_ENABLED'] = True
    # owner 层确认全开：disabled_modules 无本用户任何行
    prefs = app.extensions['module_preferences']
    assert prefs.disabled('u1') == set()
    # 造一条真实活动：若急停未生效，API 将返回 has_advice=True（证明门在数据之前短路）
    store.add('u1', {'source': 'fit', 'sport': 'running',
                     'start_time': '2026-11-10T04:00:00+00:00',
                     'distance_m': 15000, 'duration_s': 3000, 'avg_hr': 160})
    c = _login(app, 'u1')
    r = c.get('/api/running/training-advice')
    assert r.status_code == 404, '急停开时建议 API 必须 404，即使 owner 层全开'
    assert c.get('/training-advice').status_code == 404
    # 急停不可被 owner 层解除：owner 重新「启用」所有模块后仍 404
    for module in ('share_card', 'export', 'nutrition', 'video_library'):
        prefs.set_enabled('u1', module, True)
    assert c.get('/api/running/training-advice').status_code == 404


def test_killswitch_recovery_after_clear(env):
    """急停关后恢复：同一 app 实例急停置回 False → 旗标开时 API/页面恢复 200。"""
    app, _ = env
    app.config['TRAINING_ADVICE_ENABLED'] = True
    app.config['POSE_AI_DISABLED'] = True
    c = _login(app, 'u1')
    assert c.get('/api/running/training-advice').status_code == 404
    assert c.get('/training-advice').status_code == 404
    # 运维解除急停
    app.config['POSE_AI_DISABLED'] = False
    assert c.get('/api/running/training-advice').status_code == 200
    assert c.get('/training-advice').status_code == 200
    assert c.get('/api/running/dashboard').get_json()['training_advice_enabled'] is True


def test_killswitch_dashboard_flag_wiring(env):
    """dashboard 的 training_advice_enabled 是总览入口（adviceEntry）显隐的接线源：
    急停开时必须 False（即使旗标开），否则总览入口仍渲染。"""
    app, _ = env
    app.config['TRAINING_ADVICE_ENABLED'] = True
    app.config['POSE_AI_DISABLED'] = True
    c = _login(app, 'u1')
    assert c.get('/api/running/dashboard').get_json()['training_advice_enabled'] is False


def test_killswitch_env_var_wiring(tmp_path):
    """POSE_AI_DISABLED=1 环境变量 → config True（setdefault 接线，与既有旗标同模式）。"""
    import os
    os.environ['POSE_AI_DISABLED'] = '1'
    try:
        app = Flask(__name__, static_folder='../../static', static_url_path='')
        app.config['TESTING'] = True

        @app.before_request
        def user():
            g.current_user = {'id': 'u1'}

        register_running(app, data_dir=tmp_path)
        assert app.config['POSE_AI_DISABLED'] is True
        c = app.test_client()
        assert c.get('/api/running/training-advice').status_code == 404
        assert c.get('/training-advice').status_code == 404
    finally:
        os.environ.pop('POSE_AI_DISABLED', None)


def test_killswitch_no_store_headers_unchanged(env):
    """急停开时既有 no-store 响应头语义不变（404 也带 no-store）。"""
    app, _ = env
    app.config['TRAINING_ADVICE_ENABLED'] = True
    app.config['POSE_AI_DISABLED'] = True
    c = _login(app, 'u1')
    assert 'no-store' in c.get('/api/running/training-advice').headers['Cache-Control']
