"""三旗标默认关＝零行为变化证明（GARMIN_API_FIT / SUBTYPE_BACKFILL / GARMIN_HEALTH_SHARDS）。
不设置任何旗标环境变量 → 全默认关。断言：
- 三旗标 config 均为 False；
- 切片A fit-download 端点 404（无连接/有连接都 404）；
- 切片B backfill 端点 404；列表 API 忽略 subtype 参数（返回全量）；subtype_filter_enabled=False；
- 切片C 读/拉取端点 404；
- schema 已 v15（health_shards 表存在）但表为空（零写入）；
- 2.18.0 解释层：TRAINING_ADVICE_ENABLED 默认关 → 建议端点/页面 404（既有语义不变）；
  旗标开＋生产零数据场景（无活动、无 health_shards）→ 200＝原样＋空 recovery_context
  （has_recovery=False、四指标全 null、不出现编造数值）＋explanation_version；
- 保护模块不受影响（本脚本不改任何保护模块）。
"""
import os
import sqlite3
import subprocess
import sys
import tempfile
from unittest.mock import patch

# 确保无任何旗标环境变量（默认关）
for f in ('GARMIN_API_FIT_ENABLED', 'SUBTYPE_BACKFILL_ENABLED', 'GARMIN_HEALTH_SHARDS_ENABLED',
          'GARMIN_LIVE_ENABLED', 'GARMIN_AUTO_SYNC_ENABLED', 'TRAINING_ADVICE_ENABLED',
          'POSE_AI_DISABLED', 'OPENAPI_SPEC_ENABLED', 'WEBHOOK_ENABLED',
          'FIELD_ENCRYPTION_ENABLED', 'FIELD_ENCRYPTION_USE_KEYRING', 'GARMIN_KEY_SECRET'):
    os.environ.pop(f, None)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from flask import Flask, g  # noqa: E402
from running import register_running  # noqa: E402
from running.running_store import RunningStore  # noqa: E402
from release_info import VERSION, CAPABILITIES  # noqa: E402

results = []
def check(name, cond, detail=''):
    results.append((name, bool(cond), detail))
    print(('PASS' if cond else 'FAIL'), name, ('— ' + detail if detail else ''))

app = Flask(__name__, static_folder='../../static', static_url_path='')
app.config['TESTING'] = True
uid = [1]
@app.before_request
def user():
    if uid[0] is not None:
        g.current_user = {'id': uid[0]}
register_running(app, data_dir=tempfile.mkdtemp())
c = app.test_client()

# 1) 三旗标默认关
check('flag GARMIN_API_FIT_ENABLED 默认关', app.config['GARMIN_API_FIT_ENABLED'] is False)
check('flag SUBTYPE_BACKFILL_ENABLED 默认关', app.config['SUBTYPE_BACKFILL_ENABLED'] is False)
check('flag GARMIN_HEALTH_SHARDS_ENABLED 默认关', app.config['GARMIN_HEALTH_SHARDS_ENABLED'] is False)

# 2) 切片A：fit-download 404（无连接）
r = c.post('/api/running/garmin/fit-download', json={'activity_id': 1})
check('切片A fit-download 无连接 404', r.status_code == 404, 'status=%d' % r.status_code)
# demo 连接后仍 404
c.post('/api/running/garmin/connect', json={'mode': 'demo', 'expiry': '2027-06-01'})
r = c.post('/api/running/garmin/fit-download', json={'activity_id': 1})
check('切片A fit-download 有连接仍 404', r.status_code == 404, 'status=%d' % r.status_code)

# 3) 切片B：backfill 404；列表 API 忽略 subtype 参数
r = c.post('/api/running/subtype/backfill', json={})
check('切片B backfill 404', r.status_code == 404, 'status=%d' % r.status_code)
store = app.extensions['running_store']
store.add(1, dict(start_time='2026-11-01T06:00:00+00:00', sport='running', distance_m=5000,
                  duration_s=1800, source='api', subtype='treadmill'))
store.add(1, dict(start_time='2026-11-02T06:00:00+00:00', sport='running', distance_m=6000,
                  duration_s=1900, source='api', subtype=None))
n_all = len(c.get('/api/running/activities').json['activities'])
n_sub = len(c.get('/api/running/activities?subtype=treadmill').json['activities'])
n_bogus = len(c.get('/api/running/activities?subtype=bogus').json['activities'])
check('切片B 列表 API 忽略 subtype 参数（返回全量）', n_all == n_sub == n_bogus == 2,
      'all=%d sub=%d bogus=%d' % (n_all, n_sub, n_bogus))
check('切片B subtype_filter_enabled=False',
      c.get('/api/running/activities').json['subtype_filter_enabled'] is False)

# 4) 切片C：读/拉取 404
r = c.get('/api/running/health-shards')
check('切片C 读端点 404', r.status_code == 404, 'status=%d' % r.status_code)
r = c.post('/api/running/health-shards/fetch', json={})
check('切片C 拉取端点 404', r.status_code == 404, 'status=%d' % r.status_code)

# 5) schema v15 但 health_shards 表为空（零写入）
with store.conn() as conn:
    uv = conn.execute('PRAGMA user_version').fetchone()[0]
    hs_exists = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='health_shards'").fetchone()
    hs_count = conn.execute('SELECT COUNT(*) FROM health_shards').fetchone()[0]
check('schema 已 v15', uv == 15, 'user_version=%d' % uv)
check('health_shards 表存在（additive）', hs_exists is not None)
check('health_shards 表为空（零写入）', hs_count == 0, 'count=%d' % hs_count)

# 6) 版本/能力
check('VERSION 2.22.0', VERSION == '2.22.0', VERSION)
check('2.21.0 可选功能能力标记', all(CAPABILITIES.get(k) == 'gated-default-off' for k in
      ('stats_paired_pace', 'weekly_paired_pace', 'nutrition_compatible_swaps')))
check('分享卡隐私策略标记', CAPABILITIES.get('share_card_privacy') == 'allowlist-local-date-only')
check('CAPABILITIES 含三标记',
      all(k in CAPABILITIES for k in ('garmin_api_fit', 'subtype_backfill', 'health_shards')))
check('CAPABILITIES 含 field_encryption/running_ui_tokens 标记',
      CAPABILITIES.get('field_encryption') == 'gated-default-off'
      and CAPABILITIES.get('running_ui_tokens') == 'presentation-only',
      str(CAPABILITIES.get('field_encryption')) + '/' + str(CAPABILITIES.get('running_ui_tokens')))

# 7) 2.18.0 解释层零行为证明（复用 TRAINING_ADVICE_ENABLED，不新增旗标）
check('POSE_AI_DISABLED 未设：不拦截下方建议旗标关/开两态', app.config['POSE_AI_DISABLED'] is False)
check('flag TRAINING_ADVICE_ENABLED 默认关', app.config['TRAINING_ADVICE_ENABLED'] is False)
r = c.get('/api/running/training-advice')
check('解释层 旗标关 建议 API 404（既有语义不变）', r.status_code == 404, 'status=%d' % r.status_code)
r = c.get('/training-advice')
check('解释层 旗标关 建议页面 404', r.status_code == 404, 'status=%d' % r.status_code)
check('CAPABILITIES 含 advice_explain 标记', 'advice_explain' in CAPABILITIES)
# 旗标开＋生产零数据场景（无活动、无 health_shards）：原样＋空 recovery_context，不出现编造数值
# 用全新 uid（99）＝零数据用户（uid 1 在切片B 段已种活动，不属零数据场景）
app.config['TRAINING_ADVICE_ENABLED'] = True
uid[0] = 99
r = c.get('/api/running/training-advice')
body = r.get_json()
check('解释层 旗标开 零数据 200', r.status_code == 200, 'status=%d' % r.status_code)
check('解释层 零数据 has_advice=False＋no_data 占位保持',
      body['has_advice'] is False and body['advice'] == []
      and body['no_data_text'] == '暂无足够数据，无法生成训练建议。')
check('解释层 explanation_version', body.get('explanation_version') == 'advice-explain-1',
      str(body.get('explanation_version')))
rc = body.get('recovery_context') or {}
check('解释层 零数据 recovery_context 全空（has_recovery=False）',
      rc.get('has_recovery') is False
      and rc.get('sleep_avg_minutes') is None and rc.get('stress_avg') is None
      and rc.get('hrv_avg_ms') is None and rc.get('body_battery_last_end') is None,
      str(rc))
def _nums(o):
    if isinstance(o, dict):
        for v in o.values():
            yield from _nums(v)
    elif isinstance(o, list):
        for v in o:
            yield from _nums(v)
    elif isinstance(o, (int, float)) and not isinstance(o, bool):
        yield o
rc_nums = list(_nums(rc))
check('解释层 零数据 recovery 不出现编造数值（仅 window.days=7）',
      all(n == 7 for n in rc_nums), str(rc_nums))
# 零数据用户（99）的响应不得含他用户（1）的活动数值（owner 隔离；精确数值匹配，非子串）
body_nums = set(_nums(body))
check('解释层 零数据 响应不含他用户活动数值',
      5000 not in body_nums and 6000 not in body_nums, str(sorted(body_nums))[:120])

# 8) 2.20.0 字段级静态加密：默认关＝零行为变化（不加解密、不改写库、不建密钥目录）
import running.running_store as _rs_mod
check('flag FIELD_ENCRYPTION_ENABLED 模块默认 False', _rs_mod.FIELD_ENCRYPTION_ENABLED is False)
check('flag FIELD_ENCRYPTION_ENABLED config 默认关', app.config['FIELD_ENCRYPTION_ENABLED'] is False,
      str(app.config['FIELD_ENCRYPTION_ENABLED']))
_tmp_data = tempfile.mkdtemp()
_store_off = RunningStore(os.path.join(_tmp_data, 'proof.db'))
_sentinel = '旗标关-明文哨兵-ZQX'
_j = _store_off.add_journal(7, dict(entry_date='2026-11-28', body='正文', private_notes=_sentinel))
with sqlite3.connect(os.path.join(_tmp_data, 'proof.db')) as _cn:
    _raw = _cn.execute('SELECT private_notes FROM journal WHERE id=?', (_j['id'],)).fetchone()[0]
check('旗标关：磁盘存原始明文（无 enc:v1: 前缀）', _raw == _sentinel, str(_raw)[:24])
check('旗标关：未在主密钥回退目录建密钥',
      not os.path.exists(os.path.join(_tmp_data, 'field-vault')))
check('旗标关：本人读路径原样返回',
      _store_off.journal(7, _j['id'])['private_notes'] == _sentinel)

from running.webhook import deliver
app.config.update(WEBHOOK_ENDPOINT='https://example.invalid/events', WEBHOOK_SECRET='x' * 32)
with patch('running.webhook.threading.Thread') as thread:
    outcome = deliver(app, {'source': 'api'}, 1)
check('WEBHOOK_ENABLED 默认关：不建投递线程', app.config['WEBHOOK_ENABLED'] is False
      and outcome == (False, 'disabled') and not thread.called)

# 复用真实 app 的隔离启动探针；上方精简 Flask app 本来就没有 spec 路由。
root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
probe = subprocess.run([sys.executable, '-m', 'pytest', '-q',
    'tests/running/test_openapi_spec.py::TestEndpointRealApp::test_flag_off_returns_404'], cwd=root)
check('OPENAPI_SPEC_ENABLED 默认关：真实 /openapi.json 返回 404', probe.returncode == 0)

failed = [n for n, ok, _ in results if not ok]
print('\n=== SUMMARY: %d/%d passed ===' % (len(results) - len(failed), len(results)))
if failed:
    print('FAILED:', failed)
    sys.exit(1)
print('ALL PASS — 三旗标＋字段加密默认关＝零行为变化')
