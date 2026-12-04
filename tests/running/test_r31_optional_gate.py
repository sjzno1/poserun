"""r31 未启用模块免发必然 404 的可选端点请求——服务端 additive 键契约。AGPL-3.0

守护：
- dashboard 响应新增 additive 键 health_shards_enabled：仅 GARMIN_HEALTH_SHARDS_ENABLED
  开才追加（关态 dashboard 响应逐字节不变＝零行为变化，前端据此免发 /health-shards 请求）；
- 既有能力键（load_enabled/training_advice_enabled/video_library_enabled/nutrition_enabled）
  语义不变，作为前端请求门控的权威来源（与总览入口显隐同一事实源）；
- 未启用模块的服务端契约不变：env 旗标关或 owner 关闭 → 端点仍 404（服务端响应逻辑零改动）；
- 能力标记 optional_module_request_gate=presentation-only 登记于 CAPABILITIES。
"""
from test_activities import web  # noqa: F401
from release_info import CAPABILITIES


def test_dashboard_health_shards_key_additive(web):
    c, uid, app = web
    assert app.config['GARMIN_HEALTH_SHARDS_ENABLED'] is False  # 默认关
    d = c.get('/api/running/dashboard').json
    assert 'health_shards_enabled' not in d, '旗标关＝键不追加（关态响应逐字节不变）'
    # 既有能力键仍在（前端门控权威来源）
    assert d['load_enabled'] is False
    assert d['training_advice_enabled'] is False
    assert d['video_library_enabled'] is False
    assert d['nutrition_enabled'] is False


def test_dashboard_health_shards_key_on_when_flag_on(web):
    c, uid, app = web
    app.config['GARMIN_HEALTH_SHARDS_ENABLED'] = True
    d = c.get('/api/running/dashboard').json
    assert d['health_shards_enabled'] is True, '旗标开＝键追加 True'


def test_disabled_module_endpoints_still_404(web):
    """服务端契约不变：未启用模块端点仍 404（前端免发只是少发，不改服务端拒绝语义）。"""
    c, uid, app = web
    assert c.get('/api/running/health-shards').status_code == 404
    assert c.get('/api/running/load').status_code == 404
    assert c.get('/api/running/training-advice').status_code == 404
    assert c.get('/api/running/videos').status_code == 404
    assert c.get('/api/running/nutrition').status_code == 404


def test_capability_marker_registered():
    assert CAPABILITIES.get('optional_module_request_gate') == 'presentation-only'
