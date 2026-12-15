"""旗标默认关＝零行为变化证明（GARMIN_API_FIT / SUBTYPE_BACKFILL / GARMIN_HEALTH_SHARDS
＋ FIELD_ENCRYPTION ＋ C.1 journal / C.2 gear / C.3 activities 字段级并发合并）。
不设置任何旗标环境变量 → 全默认关。断言：
- 三旗标 config 均为 False；
- 切片A fit-download 端点 404（无连接/有连接都 404）；
- 切片B backfill 端点 404；列表 API 忽略 subtype 参数（返回全量）；subtype_filter_enabled=False；
- 切片C 读/拉取端点 404；
- schema 已 v18（health_shards 表存在但零写入；journal/gear 的 revision+field_stamps_json 与
  activities.field_stamps_json 列存在但旗标关时零写入、响应键集与基线一致，activities.revision
  为基线既有列（本就对外可见，关态删除也不 bump）；版本链仍只有既有 activity_revisions 一张表；
  三个合并旗标互相独立，陈旧 base_revision 一律被忽略、绝不抛 RevisionConflict）；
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
          'FIELD_ENCRYPTION_ENABLED', 'FIELD_ENCRYPTION_USE_KEYRING', 'GARMIN_KEY_SECRET',
          'JOURNAL_FIELD_MERGE_ENABLED', 'GEAR_FIELD_MERGE_ENABLED'):
    os.environ.pop(f, None)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from flask import Flask, g  # noqa: E402
from running import register_running  # noqa: E402
from running.running_store import RunningStore  # noqa: E402
from running.running_store import SCHEMA_VERSION  # noqa: E402  (r42c 断言同步)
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

# 0) r30：PAGE_PREF_OWNER_HINT_ENABLED 默认关 → 关态零 Set-Cookie
check('r30 flag PAGE_PREF_OWNER_HINT_ENABLED 默认关', app.config['PAGE_PREF_OWNER_HINT_ENABLED'] is False)
_r_sc = c.get('/api/running/activities')
_sc_names = [h.split('=', 1)[0] for h in _r_sc.headers.getlist('Set-Cookie')]
check('r30 关态：GET /api/running/activities 无 running_page_owner', 'running_page_owner' not in _sc_names,
      str(_r_sc.headers.getlist('Set-Cookie')))
_r_sc2 = c.post('/api/auth/logout')
_sc_names2 = [h.split('=', 1)[0] for h in _r_sc2.headers.getlist('Set-Cookie')]
check('r30 关态：POST /api/auth/logout 无 running_page_owner', 'running_page_owner' not in _sc_names2,
      str(_r_sc2.headers.getlist('Set-Cookie')))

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
check('schema 已 v%d' % SCHEMA_VERSION, uv == SCHEMA_VERSION, 'user_version=%d' % uv)
check('health_shards 表存在（additive）', hs_exists is not None)
check('health_shards 表为空（零写入）', hs_count == 0, 'count=%d' % hs_count)

# 6) 版本/能力
check('VERSION 2.32.0', VERSION == '2.32.0', VERSION)
check('CAPABILITIES 含 r24 扩围＋r25 海拔标记（均无新旗标）',
      CAPABILITIES.get('lap_backfill_legacy_scope') == 'additive-no-new-flag'
      and CAPABILITIES.get('elevation_backfill') == 'additive-no-new-flag',
      str(CAPABILITIES.get('lap_backfill_legacy_scope')) + '/' + str(CAPABILITIES.get('elevation_backfill')))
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

# 9) C.1/C.2 字段级并发合并：两旗标默认关＝零行为变化（journal 既有契约 ＋ gear 本片新增序列）
check('flag JOURNAL_FIELD_MERGE_ENABLED 模块默认 False', _rs_mod.JOURNAL_FIELD_MERGE_ENABLED is False)
check('flag GEAR_FIELD_MERGE_ENABLED 模块默认 False', _rs_mod.GEAR_FIELD_MERGE_ENABLED is False)
check('flag JOURNAL_FIELD_MERGE_ENABLED config 默认关', app.config['JOURNAL_FIELD_MERGE_ENABLED'] is False)
check('flag GEAR_FIELD_MERGE_ENABLED config 默认关', app.config['GEAR_FIELD_MERGE_ENABLED'] is False)
_g = _store_off.add_gear(7, dict(name='证明鞋', brand_model='牌Z', max_distance_km=600))
check('旗标关：gear 响应键集无 revision/field_stamps_json',
      'revision' not in _g and 'field_stamps_json' not in _g, str(sorted(_g))[:160])
with sqlite3.connect(os.path.join(_tmp_data, 'proof.db')) as _cn:
    _grow = _cn.execute('SELECT revision, field_stamps_json FROM gear WHERE id=?', (_g['id'],)).fetchone()
check('旗标关：gear 新列零写入（revision DEFAULT 0、时间戳 NULL）',
      _grow[0] == 0 and _grow[1] is None, str(_grow))
_gu = _store_off.update_gear(7, _g['id'], {'name': '关态改名'})
assert _gu is not None
check('旗标关：update_gear 忽略一切乐观锁语义（无 base_revision 参数也可用）',
      _gu['name'] == '关态改名' and 'revision' not in _gu)
try:
    _store_off.update_gear(7, _g['id'], {'name': '陈旧基线'}, base_revision=999)
    _locked = False  # 关态：即使传了荒谬 base_revision 也不抛冲突（与旧行为一致）
except _rs_mod.RevisionConflict:
    _locked = True
check('旗标关：陈旧 base_revision 绝不触发 409（旧客户端零变化）', _locked is False)
try:
    _store_off.retire_gear(7, _g['id'], base_revision=999)
    _rlocked = False
except _rs_mod.RevisionConflict:
    _rlocked = True
check('旗标关：退役陈旧 base_revision 也不触发 409', _rlocked is False)
check('旗标关：journal 端点同样零牵连（陈旧基线忽略、不抛冲突）',
      _store_off.update_journal(7, _j['id'], {'body': '关态改正文'}, base_revision=999)
      is not None)

# 10) C.3 activities 字段级并发合并：第三旗标默认关＝零行为变化（本片新增序列，含活动专属链路）
check('flag ACTIVITY_FIELD_MERGE_ENABLED 模块默认 False', _rs_mod.ACTIVITY_FIELD_MERGE_ENABLED is False)
check('flag ACTIVITY_FIELD_MERGE_ENABLED config 默认关',
      app.config['ACTIVITY_FIELD_MERGE_ENABLED'] is False, str(app.config['ACTIVITY_FIELD_MERGE_ENABLED']))
_a = _store_off.add_manual(7, dict(start_time='2026-11-25T06:00:00+00:00', distance_m=8300,
                                   duration_s=2460, avg_hr=152, notes='原始备注'))[0]
check('旗标关：activities 对外投影无 field_stamps_json（revision 基线本就可见）',
      'field_stamps_json' not in _a and _a['revision'] == 0, str(sorted(_a))[:200])
with sqlite3.connect(os.path.join(_tmp_data, 'proof.db')) as _cn:
    _arow = _cn.execute('SELECT revision, field_stamps_json FROM activities WHERE id=?', (_a['id'],)).fetchone()
check('旗标关：activities.field_stamps_json 零写入（列存在但保持 NULL）',
      _arow[0] == 0 and _arow[1] is None, str(_arow))
_au = _store_off.update_manual(7, _a['id'], {'notes': '关态改备注'})
assert _au is not None
check('旗标关：update_manual 忽略一切乐观锁语义（无 base_revision 参数也可用）',
      _au['notes'] == '关态改备注' and 'field_stamps_json' not in _au)
try:
    _store_off.update_manual(7, _a['id'], {'notes': '陈旧基线'}, base_revision=999)
    _alocked = False
except _rs_mod.RevisionConflict:
    _alocked = True
check('旗标关：陈旧 base_revision 绝不触发 409（旧客户端零变化）', _alocked is False)
with sqlite3.connect(os.path.join(_tmp_data, 'proof.db')) as _cn:
    _rev_before = _cn.execute('SELECT revision FROM activities WHERE id=?', (_a['id'],)).fetchone()[0]
try:
    _store_off.soft_delete(7, _a['id'], base_revision=999)
    _adlocked = False
except _rs_mod.RevisionConflict:
    _adlocked = True
check('旗标关：软删陈旧 base_revision 也不触发 409（删除保持旧语义）', _adlocked is False)
with sqlite3.connect(os.path.join(_tmp_data, 'proof.db')) as _cn:
    _arow2 = _cn.execute('SELECT revision, field_stamps_json, deleted_at FROM activities WHERE id=?',
                         (_a['id'],)).fetchone()
check('旗标关：删后 revision 不 bump、时间戳列仍 NULL（既有语义）',
      _arow2[0] == _rev_before and _arow2[1] is None and _arow2[2] is not None,
      'before=%d after=%s' % (_rev_before, _arow2))
_hist = _store_off.revisions(7, _a['id'])
check('旗标关：版本链仍只有既有 activity_revisions（两次关态更正＝两条快照，无第二张表）',
      _hist is not None and len(_hist) == 2 and sorted(_hist[0]) == ['activity_id', 'changed_at', 'id', 'prior_json'],
      'n=%s' % (len(_hist) if _hist is not None else None))
_dash = c.get('/api/running/dashboard?timezone=UTC')
check('旗标关：dashboard 不广告 activity_field_merge_enabled',
      _dash.status_code == 200 and 'activity_field_merge_enabled' not in _dash.json,
      'status=%d keys=%s' % (_dash.status_code, sorted(_dash.json)[:6] if _dash.status_code == 200 else ''))

# === 7) r22 逐圈 LAPS_IMPORT_ENABLED：关态＝FIT 圈提取根本不发生（零行为变化） ===
sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'tests'))
import io  # noqa: E402
import xml.etree.ElementTree as ET  # noqa: E402
from conftest import fit_with_laps_bytes  # noqa: E402  与单测同一夹具（同一字节）
from running import track_import as _ti_mod  # noqa: E402

_LAPS = [dict(start_time=1163808000, elapsed_s=300.0, timer_s=300.0, distance_m=1000.0, hr=150),
         dict(start_time=1163808300, elapsed_s=312.0, timer_s=310.0, distance_m=1000.0, hr=155),
         dict(start_time=1163808612, elapsed_s=297.0, timer_s=295.0, distance_m=1000.0),
         dict(start_time=1163808907, elapsed_s=306.0, timer_s=305.0, hr=160),
         dict(start_time=1163809213, elapsed_s=380.0, timer_s=378.0, distance_m=990.0, hr=161)]
_fit_raw = fit_with_laps_bytes(_LAPS, session_distance_m=4990.0, session_timer_s=1588.0)
check('flag LAPS_IMPORT_ENABLED 模块默认 False', _ti_mod.LAPS_IMPORT_ENABLED is False)
check('flag LAPS_IMPORT_ENABLED config 默认关',
      app.config['LAPS_IMPORT_ENABLED'] is False, str(app.config.get('LAPS_IMPORT_ENABLED')))
_act_off, _laps_off = _ti_mod.parse_upload('proof.fit', _fit_raw)
check('关态：parse_upload 对含 5 条 Lap 消息的 FIT 仍返回空圈列表（连扫都不扫）',
      _laps_off == [] and _act_off['distance_m'] == 4990.0, 'laps=%s' % (_laps_off,))
_ti_mod.LAPS_IMPORT_ENABLED = True
_act_on, _laps_on = _ti_mod.parse_upload('proof.fit', _fit_raw)
_ti_mod.LAPS_IMPORT_ENABLED = False
check('开态对照：同一字节解析出 5 圈（证明关态确实是旗标短路而非文件无圈）',
      len(_laps_on) == 5 and sorted(_laps_on[0]) == ['avg_hr', 'distance_m', 'duration_s',
                                                     'lap_index', 'start_time'],
      'n=%d keys=%s' % (len(_laps_on), sorted(_laps_on[0])))
_tcx_probe_lap = ET.fromstring(
    '<Lap xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2" '
    'StartTime="2026-06-01T06:00:00Z"><TotalTimeSeconds>600</TotalTimeSeconds>'
    '<DistanceMeters>3000</DistanceMeters><AverageHeartRateBpm><Value>150</Value>'
    '</AverageHeartRateBpm></Lap>')
check('开态键集与基线 TCX 圈键集逐字相同（不另立字段）',
      sorted(_laps_on[0]) == sorted(_ti_mod._tcx_lap(0, _tcx_probe_lap)),
      'fit=%s tcx=%s' % (sorted(_laps_on[0]), sorted(_ti_mod._tcx_lap(0, _tcx_probe_lap))))
c.post('/api/running/garmin/connect', json={'mode': 'demo', 'expiry': '2027-06-01'})
r = c.post('/api/running/activities/import', data={'file': (io.BytesIO(_fit_raw), 'proof.fit')})
_fit_id = r.json['activity']['id'] if r.status_code in (200, 201) else None
check('关态：FIT 导入 201 且响应 laps 空', r.status_code == 201 and r.json['laps'] == [],
      'status=%d' % r.status_code)
check('关态：导入响应键集＝基线（无 laps_enabled）',
      sorted(r.json) == ['activity', 'duplicate', 'laps'], str(sorted(r.json)))
d = c.get('/api/running/activities/%s' % _fit_id)
check('关态：详情响应键集＝基线（无 laps_enabled）',
      sorted(d.json) == ['activity', 'evidence_status', 'laps', 'score'], str(sorted(d.json)))
check('关态：详情 laps 空', d.json['laps'] == [], str(d.json['laps'])[:120])
with store.conn() as conn:
    _n_fit = conn.execute('SELECT COUNT(*) FROM laps WHERE activity_id=?', (_fit_id,)).fetchone()[0]
    _n_all = conn.execute('SELECT COUNT(*) FROM laps').fetchone()[0]
check('关态：laps 表对该 FIT 零行（且全表零行）', _n_fit == 0 and _n_all == 0,
      'fit=%d all=%d' % (_n_fit, _n_all))
check('关态：dashboard 不广告 laps 能力位',
      'laps_import_enabled' not in c.get('/api/running/dashboard?timezone=UTC').json
      and 'laps_enabled' not in c.get('/api/running/dashboard?timezone=UTC').json,
      str(sorted(c.get('/api/running/dashboard?timezone=UTC').json))[:200])
# 基线既有 TCX 圈路径不受本片开关影响（关态仍照旧写圈＝零变化）
_tcx = ('<?xml version="1.0"?><TrainingCenterDatabase '
        'xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2"><Activities>'
        '<Activity Sport="Running"><Id>2026-06-01T06:00:00Z</Id>'
        '<Lap StartTime="2026-06-01T06:00:00Z"><TotalTimeSeconds>600</TotalTimeSeconds>'
        '<DistanceMeters>3000</DistanceMeters><AverageHeartRateBpm><Value>150</Value>'
        '</AverageHeartRateBpm></Lap>'
        '<Lap StartTime="2026-06-01T06:10:00Z"><TotalTimeSeconds>540</TotalTimeSeconds>'
        '<DistanceMeters>2500</DistanceMeters><AverageHeartRateBpm><Value>160</Value>'
        '</AverageHeartRateBpm></Lap></Activity></Activities></TrainingCenterDatabase>').encode()
r = c.post('/api/running/activities/import', data={'file': (io.BytesIO(_tcx), 'proof.tcx')})
_tcx_id = r.json['activity']['id'] if r.status_code in (200, 201) else None
check('关态不动基线 TCX 圈语义：TCX 仍写入 2 圈',
      r.status_code == 201 and len(r.json['laps']) == 2, 'status=%d n=%s' % (
          r.status_code, len(r.json.get('laps', []))))
with store.conn() as conn:
    _n_tcx = conn.execute('SELECT COUNT(*) FROM laps WHERE activity_id=?', (_tcx_id,)).fetchone()[0]
    _lap_cols = [x[1] for x in conn.execute('PRAGMA table_info(laps)')]
check('关态：laps 表仅 TCX 行（2 行），FIT 行仍 0', _n_tcx == 2, 'tcx=%d' % _n_tcx)
check('schema additive 红线：laps 表列集与基线逐字相同（本片未动 schema）',
      _lap_cols == ['user_id', 'activity_id', 'lap_index', 'start_time', 'distance_m',
                    'duration_s', 'avg_hr'], str(_lap_cols))
check('schema 版本仍为当前 SCHEMA_VERSION（off 路径零额外迁移）', uv == SCHEMA_VERSION, 'user_version=%d' % uv)

# === 8) r23 历史圈数补采 LAP_BACKFILL_ENABLED：关态＝端点 404、状态无新键、候选集从不被查询 ===
from running import lap_backfill as _lb_mod  # noqa: E402

check('flag LAP_BACKFILL_ENABLED config 默认关',
      app.config['LAP_BACKFILL_ENABLED'] is False, str(app.config.get('LAP_BACKFILL_ENABLED')))
r = c.post('/api/running/garmin/lap-backfill', json={})
check('关态：补采端点无连接 404', r.status_code == 404, 'status=%d' % r.status_code)
_body = c.get('/api/running/garmin').json
check('POSE_GARMIN_LEDGER_ENABLED 默认关', app.config['POSE_GARMIN_LEDGER_ENABLED'] is False)
check('关态无台账字段和面板', 'sync_ledger' not in _body and 'garminLedger' not in c.get('/garmin.html').get_data(as_text=True))
with store.conn() as _ledger_conn:
    check('关态无台账行', _ledger_conn.execute('SELECT COUNT(*) FROM garmin_sync_runs').fetchone()[0] == 0)
check('关态：佳明状态无 lap_backfill 键（键集＝基线）',
      'lap_backfill' not in _body and sorted(_body) in (
          ['days_remaining', 'expiry', 'mode', 'notice', 'renewal_due', 'status', 'sync'],
          ['notice', 'status']), 'keys=%s' % sorted(_body))
_laps_before = None
with store.conn() as conn:
    _laps_before = conn.execute('SELECT COUNT(*) FROM laps').fetchone()[0]
check('关态：调用端点后 laps 表零变化', _laps_before == 2, 'laps=%d' % _laps_before)
# 候选集口径（读侧，旗标关时无人调用）：只有本人＋garmin_api＋带佳明 ID＋当前零圈才入候选
_uid2 = 99
store.add(_uid2, dict(start_time='2026-11-10T06:00:00+00:00', sport='running', distance_m=5000,
                      duration_s=1800, source='garmin_api', garmin_activity_id='8801'))
store.add(1, dict(start_time='2026-11-11T06:00:00+00:00', sport='running', distance_m=5000,
                  duration_s=1800, source='demo', garmin_activity_id='8802'))
store.add(1, dict(start_time='2026-11-12T06:00:00+00:00', sport='running', distance_m=5000,
                  duration_s=1800, source='zip'))
check('候选集排除 demo 行（演示数据永不进补采候选）',
      [r['garmin_activity_id'] for r in _lb_mod.pending_lap_activities(store, 1)] == [],
      str(_lb_mod.pending_lap_activities(store, 1)))
check('候选集只取本人', _lb_mod.count_pending_laps(store, 1) == 0
      and _lb_mod.count_pending_laps(store, _uid2) == 1,
      'uid1=%d uid99=%d' % (_lb_mod.count_pending_laps(store, 1), _lb_mod.count_pending_laps(store, _uid2)))
# 已有圈（TCX 导入那两条 lap 行所属活动）不得再入候选
_uid2_laps_act = _lb_mod.count_pending_laps(store, _uid2)
with store.conn() as conn:
    conn.execute("UPDATE activities SET deleted_at=datetime('now') WHERE user_id=? AND garmin_activity_id='8801'",
                 (_uid2,))
check('候选集排除软删行', _lb_mod.count_pending_laps(store, _uid2) == 0,
      'before=%d after=%d' % (_uid2_laps_act, _lb_mod.count_pending_laps(store, _uid2)))
check('关态佳明页面零补采节点（HTML 未内嵌面板）',
      'lapBackfill' not in c.get('/garmin.html').get_data(as_text=True).lower()
      and '补齐历史圈数' not in c.get('/garmin.html').get_data(as_text=True), '')

# === 8b) r24 扩围：候选白名单纳入 legacy 'api'，其余来源仍排除（读侧口径，旗标关时无人调用） ===
check('r24 白名单常量＝garmin_api＋api（唯一事实源）', _lb_mod.BACKFILL_SOURCES == ('garmin_api', 'api'),
      str(_lb_mod.BACKFILL_SOURCES))
store.add(1, dict(start_time='2026-11-20T06:00:00+00:00', sport='running', distance_m=5000,
                  duration_s=1800, source='api', garmin_activity_id='8810'))
store.add(1, dict(start_time='2026-11-21T06:00:00+00:00', sport='running', distance_m=5000,
                  duration_s=1800, source='fit', garmin_activity_id='8811'))
store.add(1, dict(start_time='2026-11-22T06:00:00+00:00', sport='running', distance_m=5000,
                  duration_s=1800, source='api', garmin_activity_id=''))
check('r24 legacy api 行入候选（生产 86 行历史自此可补）',
      [r['garmin_activity_id'] for r in _lb_mod.pending_lap_activities(store, 1)] == ['8810'],
      str(_lb_mod.pending_lap_activities(store, 1)))
check('r24 fit 行与空串 ID 的 api 行仍排除',
      _lb_mod.count_pending_laps(store, 1) == 1, 'pending=%d' % _lb_mod.count_pending_laps(store, 1))
with store.conn() as conn:
    conn.execute("UPDATE activities SET deleted_at=datetime('now') WHERE garmin_activity_id='8810'")
check('r24 软删 legacy api 行不入候选', _lb_mod.count_pending_laps(store, 1) == 0,
      'pending=%d' % _lb_mod.count_pending_laps(store, 1))

# === 8c) r25 海拔回填：旗标关（LAP_BACKFILL_ENABLED 默认关）＝elevation_gain_m 零行为变化 ===
from running import fit_import as _fi_mod  # noqa: E402  共享解析路径
from running.garmin_api_fit import import_api_fit as _import_api_fit  # noqa: E402

_fit_ascent_raw = fit_with_laps_bytes(
    [dict(start_time=1163808000, elapsed_s=300.0, timer_s=300.0, distance_m=1000.0, hr=150,
          ascent=12),
     dict(start_time=1163808300, elapsed_s=312.0, timer_s=310.0, distance_m=1000.0, hr=155,
          ascent=9),
     dict(start_time=1163808612, elapsed_s=297.0, timer_s=295.0, distance_m=990.0)],
    session_distance_m=4990.0, session_timer_s=1588.0, with_ascent=True, session_ascent=33)
check('r25 夹具确实带 total_ascent（session 33 / lap 12+9）——关态是旗标短路而非无数据',
      _fi_mod.parse_fit_with_laps(_fit_ascent_raw, want_elevation=True)[0]['elevation_gain_m']
      == 33.0)
_act_no_elev, _laps_no_elev = _ti_mod.parse_upload('proof.fit', _fit_ascent_raw)
check('r25 关态：parse_upload 的 FIT 摘要无 elevation_gain_m 键（连键都不出现）',
      'elevation_gain_m' not in _act_no_elev, str(sorted(_act_no_elev)))
check('r25 关态：want_elevation 是默认 False 的可选出参（显式关同样不出键）',
      _fi_mod._parse_fit.__defaults__ == (False,)
      and 'elevation_gain_m' not in _fi_mod.parse_fit_with_laps(_fit_ascent_raw,
                                                               want_elevation=False)[0],
      'defaults=%s' % (_fi_mod._parse_fit.__defaults__,))
check('r25 关态：键集＝基线 9 键（开态只多 elevation_gain_m 一键）',
      sorted(_act_no_elev) == ['avg_hr', 'device', 'distance_m', 'duration_s', 'file_sha256',
                               'source', 'sport', 'start_time', 'subtype'], str(sorted(_act_no_elev)))
_act_plain = _ti_mod.parse_upload('proof.gpx', (
    '<?xml version="1.0"?><gpx version="1.1" creator="p" '
    'xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>'
    '<trkpt lat="31.0" lon="121.0"><ele>10</ele><time>2026-06-01T06:00:00Z</time></trkpt>'
    '<trkpt lat="31.001" lon="121.0"><ele>30</ele><time>2026-06-01T06:01:00Z</time></trkpt>'
    '</trkseg></trk></gpx>').encode())[0]
check('r25 关态：GPX 既有海拔算法不受影响（20.0 照旧产出，本片不碰它）',
      _act_plain['elevation_gain_m'] == 20.0, str(_act_plain['elevation_gain_m']))
check('r25 唯一门默认关', app.config['LAP_BACKFILL_ENABLED'] is False,
      str(app.config.get('LAP_BACKFILL_ENABLED')))
_legacy = store.add(1, dict(start_time='2026-11-26T06:00:00+00:00', sport='running',
                            distance_m=5000, duration_s=1800, source='api',
                            garmin_activity_id='8820'))[0]
_st, _rs = _import_api_fit(1, _fit_ascent_raw, store, {}, garmin_activity_id='8820', enrich=True)
with store.conn() as conn:
    _ev = conn.execute('SELECT elevation_gain_m FROM activities WHERE id=?',
                       (_legacy['id'],)).fetchone()[0]
check('r25 关态：佳明 API 导入通路（flags 无 elevation）也不写该列', _ev is None,
      'status=%s value=%s' % (_st, _ev))
_n_elev = store.enrich_activity(1, _legacy['id'], garmin_activity_id='8820')
check('r25 关态：enrich_activity 不传 elevation_gain_m 参数＝该列零写入',
      _n_elev == 0 and store.enrich_activity(1, _legacy['id'], garmin_activity_id='8820',
                                            elevation_gain_m=None) == 0)
with store.conn() as conn:
    _filled = conn.execute('SELECT COUNT(*) FROM activities '
                           'WHERE elevation_gain_m IS NOT NULL').fetchone()[0]
check('r25 关态：整库 elevation_gain_m 仍全 NULL（含 FIT/GPX/TCX 三条导入）',
      _filled == 0, 'filled=%d' % _filled)
_r_plain = c.post('/api/running/activities/import',
                  data={'file': (io.BytesIO(_fit_ascent_raw), 'proof-elev.fit')})
with store.conn() as _cn0:
    _cols = [d[1] for d in _cn0.execute('PRAGMA table_info(activities)').fetchall()]
# 基线投影口径 = activities 列去掉 field_stamps_json（关态本就不暴露）＋无圈标记位
_base_keys = sorted(set(_cols) - {'field_stamps_json'})
check('r25 关态：普通上传响应 activity 键集＝表列基线投影（无新增键、该列仍 NULL）',
      _r_plain.status_code in (200, 201)
      and _r_plain.json['activity']['elevation_gain_m'] is None
      and sorted(_r_plain.json['activity']) == _base_keys,
      'status=%d extra=%s missing=%s' % (
          _r_plain.status_code,
          sorted(set(_r_plain.json['activity']) - set(_base_keys)),
          sorted(set(_base_keys) - set(_r_plain.json['activity']))))

# ---- r27 逐圈「无位移圈」治理（LAP_HYGIENE_ENABLED） ----
# 关态：详情响应无 lap_hygiene 键（键集与 2.26.0 基线一致）
check('r27 旗标 LAP_HYGIENE_ENABLED 默认关', app.config['LAP_HYGIENE_ENABLED'] is False,
      str(app.config.get('LAP_HYGIENE_ENABLED')))
# 造一个带圈的活动（直接写 laps 表，绕过 LAPS_IMPORT_ENABLED 门）
_hyg_act, _ = store.add(1, dict(start_time='2026-12-01T06:00:00+00:00', sport='running',
                                distance_m=5000, duration_s=1800, source='api'))
_hyg_laps = [
    {'lap_index': 1, 'start_time': '2026-12-01T06:00:00+00:00', 'distance_m': 5.0, 'duration_s': 30.0, 'avg_hr': None},
    {'lap_index': 2, 'start_time': '2026-12-01T06:00:30+00:00', 'distance_m': 0.0, 'duration_s': 45.0, 'avg_hr': None},
    {'lap_index': 3, 'start_time': '2026-12-01T06:01:15+00:00', 'distance_m': 150.0, 'duration_s': 120.0, 'avg_hr': 150.0},
    {'lap_index': 4, 'start_time': '2026-12-01T06:03:15+00:00', 'distance_m': 800.0, 'duration_s': 300.0, 'avg_hr': 160.0},
]
with store.conn() as _hc:
    for _hl in _hyg_laps:
        _hc.execute('INSERT INTO laps (user_id,activity_id,lap_index,start_time,distance_m,duration_s,avg_hr) '
                    'VALUES (?,?,?,?,?,?,?)',
                    (1, _hyg_act['id'], _hl['lap_index'], _hl['start_time'],
                     _hl['distance_m'], _hl['duration_s'], _hl['avg_hr']))
# 关态详情：无 lap_hygiene 键
uid[0] = 1  # 确保以 uid 1 身份访问（前面 uid[0] 被切到 99 做零数据测试）
_r_hyg_off = c.get('/api/running/activities/%d' % _hyg_act['id'])
_hyg_off_keys = set(_r_hyg_off.json.keys())
check('r27 关态：详情响应无 lap_hygiene 键', 'lap_hygiene' not in _hyg_off_keys,
      'keys=%s' % sorted(_hyg_off_keys))
# 关态：laps 数组每行键集与数值不变
_hyg_off_laps = _r_hyg_off.json['laps']
check('r27 关态：laps 数组行数＝4', len(_hyg_off_laps) == 4, 'len=%d' % len(_hyg_off_laps))
_lap0_keys = sorted(_hyg_off_laps[0].keys())
check('r27 关态：lap 行键集＝表列基线投影',
      _lap0_keys == ['activity_id', 'avg_hr', 'distance_m', 'duration_s',
                     'lap_index', 'start_time', 'user_id'],
      str(_lap0_keys))
check('r27 关态：lap 行数值不变（distance_m=5.0）',
      _hyg_off_laps[0]['distance_m'] == 5.0, str(_hyg_off_laps[0]['distance_m']))

# 开态：只多 lap_hygiene 键
app.config['LAP_HYGIENE_ENABLED'] = True
_r_hyg_on = c.get('/api/running/activities/%d' % _hyg_act['id'])
_hyg_on_keys = set(_r_hyg_on.json.keys())
check('r27 开态：详情响应多 lap_hygiene 键', 'lap_hygiene' in _hyg_on_keys,
      'keys=%s' % sorted(_hyg_on_keys))
check('r27 开态：只多 lap_hygiene 一键（其余键集不变）',
      _hyg_on_keys - _hyg_off_keys == {'lap_hygiene'},
      'extra=%s' % sorted(_hyg_on_keys - _hyg_off_keys))
# lap_hygiene 内容校验
_hyg = _r_hyg_on.json['lap_hygiene']
check('r27 开态：lap_hygiene.counts 正确',
      _hyg['counts'] == {'total': 4, 'stationary': 2, 'short': 1, 'normal': 1},
      str(_hyg['counts']))
check('r27 开态：stationary_duration_s 正确（30+45=75）',
      _hyg['stationary_duration_s'] == 75.0, str(_hyg['stationary_duration_s']))
check('r27 开态：stationary_distance_m 正确（5+0=5）',
      _hyg['stationary_distance_m'] == 5.0, str(_hyg['stationary_distance_m']))
check('r27 开态：thresholds 回显（stationary_max_m=20.0, short_max_m=200.0）',
      _hyg['thresholds'] == {'stationary_max_m': 20.0, 'short_max_m': 200.0},
      str(_hyg['thresholds']))
# 开态：laps 数组每行键集与数值不变
_hyg_on_laps = _r_hyg_on.json['laps']
check('r27 开态：laps 数组行数不变（4）', len(_hyg_on_laps) == 4, 'len=%d' % len(_hyg_on_laps))
check('r27 开态：lap 行键集不变',
      sorted(_hyg_on_laps[0].keys()) == _lap0_keys, str(sorted(_hyg_on_laps[0].keys())))
check('r27 开态：lap 行数值不变（distance_m=5.0）',
      _hyg_on_laps[0]['distance_m'] == 5.0, str(_hyg_on_laps[0]['distance_m']))
check('r27 开态：lap 行数值不变（distance_m=150.0）',
      _hyg_on_laps[2]['distance_m'] == 150.0, str(_hyg_on_laps[2]['distance_m']))

# 版本与能力
check('r27 VERSION==2.32.0', VERSION == '2.32.0', VERSION)
check('r27 CAPABILITIES 含 lap_hygiene:gated-default-off',
      CAPABILITIES.get('lap_hygiene') == 'gated-default-off',
      str(CAPABILITIES.get('lap_hygiene')))

# 关态跨基线：LAPS_IMPORT 关 + LAP_HYGIENE 关 → 响应无 laps_enabled、无 lap_hygiene
app.config['LAP_HYGIENE_ENABLED'] = False
_r_hyg_both_off = c.get('/api/running/activities/%d' % _hyg_act['id'])
_hyg_both_off_keys = set(_r_hyg_both_off.json.keys())
check('r27 双关态：响应键集＝基线（无 laps_enabled、无 lap_hygiene）',
      'laps_enabled' not in _hyg_both_off_keys and 'lap_hygiene' not in _hyg_both_off_keys,
      'keys=%s' % sorted(_hyg_both_off_keys))

# ── r41（2.30.0 发版票 A）：版本钉＋新能力 fit_crc_tolerant 静态声明钉；2.31.0／2.31.1／2.31.2 票 A 顺延 ──
from release_info import SOURCE_COMMIT  # noqa: E402
check('r41 VERSION==2.32.0', VERSION == '2.32.0', VERSION)
check('r41→r66 SOURCE_COMMIT==dc3e301（实值短 sha，非 HEAD/占位符）', SOURCE_COMMIT == 'dc3e301', SOURCE_COMMIT)
check('r41 CAPABILITIES 含 fit_crc_tolerant:gated-default-off',
      CAPABILITIES.get('fit_crc_tolerant') == 'gated-default-off',
      str(CAPABILITIES.get('fit_crc_tolerant')))
check('r42c CAPABILITIES 含 advice_ack:gated-default-off（2.31.0 发版钉键）',
      CAPABILITIES.get('advice_ack') == 'gated-default-off',
      str(CAPABILITIES.get('advice_ack')))
check('r66 webhook_observability', CAPABILITIES.get('webhook_observability') == 'additive-no-new-flag',
      str(CAPABILITIES.get('webhook_observability')))
check('r66 garmin_sync_ledger', CAPABILITIES.get('garmin_sync_ledger') == 'additive-v20',
      str(CAPABILITIES.get('garmin_sync_ledger')))
check('r42c→r66 CAPABILITIES 键数 45（基线 43＋本票 2）',
      len(CAPABILITIES) == 45, 'len=%d' % len(CAPABILITIES))
check('r47→r66 CAPABILITIES 键数 45（flags 视图不占声明位）',
      len(CAPABILITIES) == 45, 'len=%d' % len(CAPABILITIES))
# 端点级动态态（health 随旗标 enabled／gated-default-off）由
# tests/running/test_release_2300_capability.py（pytest 层）与发版关态差分钉死；
# 本脚本不导入 app.py（P1 preview 层），维持既有隔离口径。

import json

# 2.32.0：r41_health_probe.py 实采关态 45 键 capabilities 原始字节，不重序列化。
tree = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
probe = subprocess.check_output([sys.executable, os.path.join(tree, 'tests/running/r41_health_probe.py'),
                                 tree, '0'], text=True, timeout=180)
off_hash = json.loads(probe.splitlines()[-1])['off_caps_sha256']
check('coach off: /api/health capabilities bytes == 2.32.0 release pin',
      off_hash == '9090246cdbae3511357f29e019aff49a7ad0c3c42251d7e39fa3a4344e568d16', off_hash)

# ── r42c：TRAINING_ADVICE_ACK_ENABLED 默认关＝零行为变化（建议采纳/忽略/撤销切片） ──
os.environ.pop('TRAINING_ADVICE_ACK_ENABLED', None)
check('r42c flag TRAINING_ADVICE_ACK_ENABLED 默认关',
      app.config['TRAINING_ADVICE_ACK_ENABLED'] is False, str(app.config.get('TRAINING_ADVICE_ACK_ENABLED')))
# 关态 PUT /advice/ack＝端点未注册（开才注册，仿 C.4）：preview 静态兜底规则使 PUT 命中
# 方法失配＝werkzeug 默认 405（Allow: GET, OPTIONS, HEAD）——与基线「从未注册该路由」逐字节一致。
_r_ackoff = c.put('/api/running/advice/ack', json={'advice_id': '0123456789abcdef', 'state': 'dismissed'})
check('r42c 关态：ack 端点不注册（方法失配默认面＝基线逐字节，HTML 非 JSON 错误体）',
      _r_ackoff.status_code == 405 and (_r_ackoff.headers.get('Content-Type') or '').startswith('text/html')
      and sorted((_r_ackoff.headers.get('Allow') or '').split(', ')) == ['GET', 'HEAD', 'OPTIONS'],
      'status=%d ct=%s allow=%s' % (_r_ackoff.status_code, _r_ackoff.headers.get('Content-Type'),
                                    _r_ackoff.headers.get('Allow')))
check('r42c 关态：ack 端点响应体无本片错误文案',
      '未启用' not in _r_ackoff.get_data(as_text=True))
# 关态建议响应键集＝基线快照（顶层与逐条均零新增；上方已置 TRAINING_ADVICE_ENABLED=True）
_r_adv_off = c.get('/api/running/training-advice?days=90')
check('r42c 关态：建议响应顶层键集＝基线快照（逐键相等）',
      _r_adv_off.status_code == 200 and sorted(_r_adv_off.json) == [
          'advice', 'assumptions', 'days', 'disclaimer', 'explanation_version', 'generated_at',
          'has_advice', 'no_data_text', 'recovery_context', 'rule_set_version', 'timezone'],
      'keys=%s' % sorted(_r_adv_off.json))
check('r42c 关态：逐条 advice 无 advice_id/ack_state 键',
      all(set(a) == {'rule_id', 'severity', 'text', 'evidence', 'rule_set_version', 'why'}
          for a in _r_adv_off.json.get('advice', [])),
      'n=%d' % len(_r_adv_off.json.get('advice', [])))
# 关态页面零渲染（复用既有 uid1，advice 旗标已开）
_page_off = c.get('/training-advice')
_page_off_html = _page_off.get_data(as_text=True)
check('r42c 关态：建议页零 ack 痕迹（旗标符号/CSS 类/门控 include 均不渲染）',
      _page_off.status_code == 200 and 'TA_ACK' not in _page_off_html
      and 'ta-ack' not in _page_off_html and 'taAck' not in _page_off_html,
      'status=%d' % _page_off.status_code)
# schema v19：advice_ack 表无条件在位（additive），但关态零写入
with store.conn() as conn:
    _aa_row = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='advice_ack'").fetchone()
    _aa_n = conn.execute('SELECT COUNT(*) FROM advice_ack').fetchone()[0]
check('r42c schema v19：advice_ack 表在位（升级无条件，与旗标解耦）', _aa_row is not None)
check('r42c 关态：advice_ack 零写入（端点被拒后仍空表）', _aa_n == 0, 'count=%d' % _aa_n)
# 唯一取值点：env 仅 '1' 开
from running.training_advice import advice_ack_on as _ack_on  # noqa: E402
check('r42c 唯一取值点：env 未设/非 1 一律关，仅 \'1\' 开',
      _ack_on(Flask('probe-env-off')) is False)
os.environ['TRAINING_ADVICE_ACK_ENABLED'] = '1'
check('r42c 唯一取值点：env \'1\' 才开', _ack_on(Flask('probe-env-on')) is True)
os.environ.pop('TRAINING_ADVICE_ACK_ENABLED', None)

failed = [n for n, ok, _ in results if not ok]
print('\n=== SUMMARY: %d/%d passed ===' % (len(results) - len(failed), len(results)))
if failed:
    print('FAILED:', failed)
    sys.exit(1)
print('ALL PASS — 全部旗标（含 C.3 activities 字段级合并）默认关＝零行为变化')
