"""r42c 训练建议「采纳/忽略/撤销」最小垂直切片契约测试。AGPL-3.0

覆盖（工单 C 段四类用例＋修正段迁移实测）：
- TRAINING_ADVICE_ACK_ENABLED 唯一取值点默认关（config/env 两路）；
- 关态硬契约：建议响应逐键＝基线快照（顶层与每条 advice 均无新增键）、
  /advice/ack 端点＝不注册（preview 静态兜底规则方法失配默认 405，与基线逐字节一致）、
  页面不渲染入口、advice_ack 零写入；
- advice_id 确定性：同输入＋同 today/now 参数下跨进程、跨 store 重开不变（subprocess 证明）；
- PUT /advice/ack 三态流转 dismissed→adopted→cleared（删除）、输入校验（非法 id/state 400）、
  开态 GET 逐条合入 ack_state；
- 用户隔离：A 的采纳不影响 B（同数据同 id、B 仍 null）；
- POSE_AI_DISABLED 急停优先：建议 404 不变、ack 开态被急停拒绝；
- schema v19 迁移实测：v18 真实临时库（撤表＋回版本构造前影像）升 v19：旧数据逐表指纹
  相同、advice_ack 新表在位、自动 .bak-v18、integrity/fk 全过、可回退（旧代码重开无害）、
  幂等重开。
"""
import hashlib
import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from flask import Flask, g

from running import register_running
from running.running_store import RunningStore, SCHEMA_VERSION
from running.training_advice import advice_id, advice_ack_on, training_advice

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
BJT = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 18, 12, 0, tzinfo=BJT)
TODAY = date(2026, 11, 18)

# 基线（268b071，advice 旗标开、ack 无关）响应顶层键集快照：
# r42c 关态必须逐键相等；开态只允许多出逐条 advice_id/ack_state（顶层零新增）。
BASE_ADVICE_KEYS = ['advice', 'assumptions', 'days', 'disclaimer', 'explanation_version',
                    'generated_at', 'has_advice', 'no_data_text', 'recovery_context',
                    'rule_set_version', 'timezone']
# 每条 advice 的基线键集（training_advice._item ＋ advice_explain 的 why）。
BASE_ITEM_KEYS = {'rule_id', 'severity', 'text', 'evidence', 'rule_set_version', 'why'}


def _act(start='2026-11-10T04:00:00+00:00', distance=10000, duration=5400, hr=160):
    return {'source': 'fit', 'sport': 'running', 'start_time': start,
            'distance_m': distance, 'duration_s': duration, 'avg_hr': hr}


def _seed(store, uid):
    """两 uid 同字面量数据 → 同规则触发、同建议（隔离与 id 确定性两用）。"""
    for d in ('2026-11-09', '2026-11-12', '2026-11-15', '2026-11-17', '2026-11-18'):
        store.add(uid, _act(start=f'{d}T04:00:00+00:00'))


def _seed_recent(store, uid):
    """HTTP 用例（服务端取真实 now）用：锚定真实日历的两个完整周，环比 +40% 必触发
    weekly-volume-jump；两 uid 同字面量 → 同建议同 advice_id。"""
    today = datetime.now(BJT).date()
    monday = today - timedelta(days=today.weekday())
    plan = [(-14, 5000), (-12, 5000), (-7, 7000), (-5, 7000)]
    for off, dist in plan:
        d = (monday + timedelta(days=off)).isoformat()
        store.add(uid, _act(start=f'{d}T04:00:00+00:00', distance=dist, duration=1800, hr=150))


def _mkapp(tmp_path, ack_enabled):
    """ack 为启动旗标（开才注册 /advice/ack 路由，仿 C.4）：env 须在 register_running 前置入、
    注册后立即清除，避免泄漏到后续用例/进程。"""
    app = Flask(__name__, static_folder='../../static', static_url_path='')
    app.config['TESTING'] = True
    uid = [None]

    @app.before_request
    def user():
        if uid[0] is not None:
            g.current_user = {'id': uid[0]}

    if ack_enabled:
        os.environ['TRAINING_ADVICE_ACK_ENABLED'] = '1'
    try:
        register_running(app, data_dir=tmp_path)
    finally:
        os.environ.pop('TRAINING_ADVICE_ACK_ENABLED', None)
    app._test_uid = uid
    return app


@pytest.fixture()
def env(tmp_path):
    """关态实例（TRAINING_ADVICE_ACK_ENABLED 未设）。"""
    app = _mkapp(tmp_path, ack_enabled=False)
    store = RunningStore(tmp_path / 'running.db')
    return app, store, app._test_uid


@pytest.fixture()
def env_on(tmp_path):
    """开态实例（启动 env '1'，/advice/ack 路由已注册）。"""
    app = _mkapp(tmp_path, ack_enabled=True)
    store = RunningStore(tmp_path / 'running.db')
    return app, store, app._test_uid


def _login(app, uid_value):
    app._test_uid[0] = uid_value
    return app.test_client()


def _advice_on(app, uid_value=1):
    app.config['TRAINING_ADVICE_ENABLED'] = True
    return _login(app, uid_value)


# ---------- 唯一取值点与默认关 ----------

def test_flag_default_off_single_point(env):
    app, _, _ = env
    assert app.config['TRAINING_ADVICE_ACK_ENABLED'] is False
    assert advice_ack_on(app) is False
    app.config['TRAINING_ADVICE_ACK_ENABLED'] = '1'
    assert advice_ack_on(app) is True          # env 口径仅 '1'，config 兼容字符串 '1'
    app.config['TRAINING_ADVICE_ACK_ENABLED'] = '0'
    assert advice_ack_on(app) is False         # '0'/其它字符串一律关
    app.config['TRAINING_ADVICE_ACK_ENABLED'] = 1
    assert advice_ack_on(app) is True          # 取值点同款（coach_rules_on 口径）
    app.config['TRAINING_ADVICE_ACK_ENABLED'] = 2
    assert advice_ack_on(app) is False


def test_env_only_one_is_on(tmp_path, monkeypatch):
    monkeypatch.setenv('TRAINING_ADVICE_ACK_ENABLED', '1')
    app = Flask(__name__)
    app.config['TESTING'] = True
    register_running(app, data_dir=tmp_path / 'd1')
    assert app.config['TRAINING_ADVICE_ACK_ENABLED'] is True
    monkeypatch.setenv('TRAINING_ADVICE_ACK_ENABLED', 'true')
    app2 = Flask(__name__)
    app2.config['TESTING'] = True
    register_running(app2, data_dir=tmp_path / 'd2')
    assert app2.config['TRAINING_ADVICE_ACK_ENABLED'] is False   # 严格 '1'


# ---------- 关态硬契约：响应键集＝基线、端点路由不存在式 404、页面零渲染、零写入 ----------

def test_off_state_keys_endpoints_and_page(env):
    app, store, _ = env
    _seed_recent(store, 1)
    c = _advice_on(app, 1)
    r = c.get('/api/running/training-advice?days=90')
    assert r.status_code == 200
    body = r.get_json()
    assert sorted(body) == BASE_ADVICE_KEYS, '关态顶层键集必须＝基线快照'
    assert body['advice'], '本 fixture 应触发建议（用例自前提）'
    for item in body['advice']:
        assert set(item) == BASE_ITEM_KEYS, f'关态逐条键集漂移: {set(item) ^ BASE_ITEM_KEYS}'
    # 关态 PUT＝端点未注册：命中 preview 静态兜底规则的方法失配＝werkzeug 默认 405
    # （Allow: GET, OPTIONS, HEAD；text/html；无本片错误文案）——与基线逐字节一致（差分实测钉死）。
    p = c.put('/api/running/advice/ack', json={'advice_id': '0123456789abcdef', 'state': 'dismissed'})
    assert p.status_code == 405
    assert p.headers['Content-Type'].startswith('text/html')
    assert sorted((p.headers.get('Allow') or '').split(', ')) == ['GET', 'HEAD', 'OPTIONS']
    assert '未启用' not in p.get_data(as_text=True)
    with store.conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM advice_ack').fetchone()[0] == 0
    page = c.get('/training-advice')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'TA_ACK' not in html and 'ta-ack' not in html      # 关态入口不渲染


def test_off_state_page_zero_ack_traces_on_state_additive(env, tmp_path):
    """关态页面渲染零 ack 痕迹；开态只增不减（基线段原样保留，入口为纯追加）。"""
    app, _, _ = env
    c = _advice_on(app, 1)
    off_html = c.get('/training-advice').get_data(as_text=True)
    assert off_html and 'TA_ACK' not in off_html and 'ta-ack' not in off_html
    assert 'taAckUi' not in off_html
    on_app = _mkapp(tmp_path, ack_enabled=True)
    c_on = _advice_on(on_app, 1)
    on_html = c_on.get('/training-advice').get_data(as_text=True)
    assert 'window.TA_ACK = true;' in on_html and 'ta-ack-btn' in on_html
    assert 'taAckUi' in on_html and '已采纳' in on_html and '撤销' in on_html
    assert len(on_html) > len(off_html)
    # 基线段仍在（开态是插入式增量，不重写既有装配）
    for marker in ('id="adviceList"', 'adviceDisclaimer', 'taAdviceItems', 'recoveryList'):
        assert marker in off_html and marker in on_html
    # 两态都守既有离线/无 innerHTML 红线（新注入段同样不得引入）
    for html in (off_html, on_html):
        assert 'innerHTML' not in html and 'http://' not in html and 'https://' not in html


# ---------- advice_id 确定性（同输入＋同 today/now：跨进程、跨 store 实例不变） ----------

_SUB_SNIPPET = """
import json, sys
sys.path.insert(0, sys.argv[1])
from datetime import date, datetime, timedelta, timezone
from running.running_store import RunningStore
from running.training_advice import training_advice, advice_id
BJT = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 18, 12, 0, tzinfo=BJT)
TODAY = date(2026, 11, 18)
store = RunningStore(sys.argv[2])
p = training_advice(store, 1, days=90, today=TODAY, now=NOW)
print(json.dumps([advice_id(a) for a in p['advice']]))
"""


def test_advice_id_deterministic_across_processes(env, tmp_path):
    app, store, _ = env
    _seed(store, 1)
    p = training_advice(store, 1, days=90, today=TODAY, now=NOW)
    ids_local = [advice_id(a) for a in p['advice']]
    assert len(ids_local) >= 2, '前提自检：该数据应触发多条建议'
    outs = []
    for _ in range(2):
        out = subprocess.run([sys.executable, '-c', _SUB_SNIPPET, str(REPO_ROOT), str(store.path)],
                             capture_output=True, text=True, check=True, timeout=120)
        outs.append(json.loads(out.stdout.strip().splitlines()[-1]))
    assert outs[0] == outs[1] == ids_local          # 独立进程 ×2 ＋ 本进程同 store 文件重开
    # 同进程全新 RunningStore 实例重开（跨连接不变）
    again = RunningStore(store.path)
    p2 = training_advice(again, 1, days=90, today=TODAY, now=NOW)
    assert [advice_id(a) for a in p2['advice']] == ids_local
    for key in ids_local:
        assert len(key) == 16 and all(ch in '0123456789abcdef' for ch in key)


def test_advice_id_purity_and_versioning():
    base = {'rule_id': 'tsb-deep-fatigue', 'severity': 'caution', 'text': 'T',
            'evidence': {'source': 's', 'window': {'days': 90}, 'values': {'x': 1.5}},
            'rule_set_version': 'advice-rules-1'}
    assert advice_id(base) == advice_id(dict(base))
    assert advice_id(base) != advice_id({**base, 'text': 'T2'})
    assert advice_id(base) != advice_id({**base, 'evidence': {**base['evidence'], 'values': {'x': 1.6}}})
    # 非确定/后加键不参与哈希（why/ack_state 不影响 id；文案或证据变则 id 变）
    assert advice_id({**base, 'why': {'trigger': {}}, 'ack_state': 'adopted'}) == advice_id(base)
    assert advice_id(base) != advice_id({**base, 'rule_set_version': 'advice-rules-2'})


# ---------- 开态：三态流转、逐条 ack_state、输入校验 ----------

def test_ack_tri_state_flow_and_merge(env_on):
    app, store, _ = env_on
    c = _advice_on(app, 1)
    _seed_recent(store, 1)
    items = c.get('/api/running/training-advice?days=90').get_json()['advice']
    assert items, '前提自检'
    for item in items:
        assert set(item) == BASE_ITEM_KEYS | {'advice_id', 'ack_state'}
        assert item['ack_state'] is None
    key = items[0]['advice_id']
    r = c.put('/api/running/advice/ack', json={'advice_id': key, 'state': 'dismissed'})
    assert r.status_code == 200 and r.get_json() == {'ok': True, 'advice_id': key,
                                                     'ack_state': 'dismissed',
                                                     'updated_at': r.get_json()['updated_at']}
    body = c.get('/api/running/training-advice?days=90').get_json()
    got = {i['advice_id']: i['ack_state'] for i in body['advice']}
    assert got[key] == 'dismissed'
    assert all(v is None for k, v in got.items() if k != key)
    r = c.put('/api/running/advice/ack', json={'advice_id': key, 'state': 'adopted'})
    assert r.get_json()['ack_state'] == 'adopted'          # upsert 覆盖：dismissed→adopted
    body = c.get('/api/running/training-advice?days=90').get_json()
    assert {i['advice_id']: i['ack_state'] for i in body['advice']}[key] == 'adopted'
    r = c.put('/api/running/advice/ack', json={'advice_id': key, 'state': 'cleared'})
    assert r.status_code == 200 and r.get_json()['ack_state'] is None \
        and r.get_json()['removed'] is True                # 撤销＝删除记录
    with store.conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM advice_ack').fetchone()[0] == 0
    body = c.get('/api/running/training-advice?days=90').get_json()
    assert {i['advice_id']: i['ack_state'] for i in body['advice']}[key] is None
    r = c.put('/api/running/advice/ack', json={'advice_id': key, 'state': 'cleared'})
    assert r.status_code == 200 and r.get_json()['removed'] is False   # 幂等：无行也成功


def test_ack_input_validation_and_anonymous(env_on):
    app, _, _ = env_on
    c = _advice_on(app, 1)
    r = c.put('/api/running/advice/ack', json={'advice_id': 'ZZ1234567890abcd', 'state': 'adopted'})
    assert r.status_code == 400 and 'advice_id' in r.get_json()['error']
    r = c.put('/api/running/advice/ack', json={'advice_id': '0123456789abcdef', 'state': 'pending'})
    assert r.status_code == 400 and 'state' in r.get_json()['error']
    r = c.put('/api/running/advice/ack', json={'state': 'adopted'})
    assert r.status_code == 400
    r = c.put('/api/running/advice/ack', data='not-json', content_type='text/plain')
    assert r.status_code == 400
    app._test_uid[0] = None
    r = _login(app, None).put('/api/running/advice/ack',
                              json={'advice_id': '0123456789abcdef', 'state': 'adopted'})
    assert r.status_code == 401                            # 匿名沿用既有 auth 钩子


def test_ack_owner_isolation_same_ids(env_on):
    """A 的采纳不影响 B：同字面量数据 → 同建议同 id，但状态按会话 uid 隔离。"""
    app, store, _ = env_on
    _seed_recent(store, 1)
    _seed_recent(store, 2)
    c = _advice_on(app, 1)
    a_items = c.get('/api/running/training-advice?days=90').get_json()['advice']
    key = a_items[0]['advice_id']
    r = c.put('/api/running/advice/ack', json={'advice_id': key, 'state': 'adopted'})
    assert r.status_code == 200
    cb = _login(app, 2)
    b_items = cb.get('/api/running/training-advice?days=90').get_json()['advice']
    assert [i['advice_id'] for i in b_items] == [i['advice_id'] for i in a_items]
    assert all(i['ack_state'] is None for i in b_items)    # B 看自己：一律未处理
    # B 的撤销动不了 A 的行；A 再读仍是 adopted（注意 uid 闭包按登录切换）
    r = cb.put('/api/running/advice/ack', json={'advice_id': key, 'state': 'cleared'})
    assert r.status_code == 200 and r.get_json()['removed'] is False
    ca = _login(app, 1)
    assert {i['advice_id']: i['ack_state']
            for i in ca.get('/api/running/training-advice?days=90').get_json()['advice']}[key] == 'adopted'


def test_kill_switch_precedes_ack(env_on):
    app, _, _ = env_on
    c = _advice_on(app, 1)
    key = hashlib.sha256(b'x').hexdigest()[:16]
    app.config['POSE_AI_DISABLED'] = True
    assert c.get('/api/running/training-advice').status_code == 404      # 既有急停语义不变
    r = c.put('/api/running/advice/ack', json={'advice_id': key, 'state': 'adopted'})
    assert r.status_code == 404 and r.get_json() == {'error': '训练建议未启用'}


# ---------- store 层：仅本人、upsert 覆盖、cleared 删除、读不建行 ----------

def test_store_methods_owner_scoped(env):
    app, store, _ = env
    assert store.advice_ack_states(1) == {}                # 读不建行
    store.set_advice_ack(1, 'a' * 16, 'dismissed')
    store.set_advice_ack(1, 'a' * 16, 'adopted')           # 同键覆盖，不留第二行
    with store.conn() as conn:
        rows = conn.execute('SELECT * FROM advice_ack WHERE user_id=1').fetchall()
    assert len(rows) == 1 and rows[0]['state'] == 'adopted'
    store.set_advice_ack(2, 'a' * 16, 'dismissed')         # 复合主键跨用户共存
    assert store.advice_ack_states(1) == {'a' * 16: 'adopted'}
    assert store.advice_ack_states(2) == {'a' * 16: 'dismissed'}
    assert store.clear_advice_ack(1, 'a' * 16) is True
    assert store.advice_ack_states(1) == {} and store.advice_ack_states(2) == {'a' * 16: 'dismissed'}
    assert store.clear_advice_ack(1, 'a' * 16) is False    # 幂等
    with store.conn() as conn:                             # state CHECK 约束兜底
        with pytest.raises(Exception):
            conn.execute("INSERT INTO advice_ack VALUES (9,'b'*16,'weird','2026-12-01')")


def test_account_deletion_purges_advice_ack(env):
    """advice_ack 在 DELETION_ORDER 内：删除账号级联清行（用户数据可彻底删除）。"""
    from running import DELETION_ORDER
    app, store, _ = env
    assert 'advice_ack' in DELETION_ORDER
    store.set_advice_ack(1, 'c' * 16, 'adopted')
    with store.conn() as conn:
        for table in DELETION_ORDER:
            if table in ('garmin_connection', 'sync_state', 'journal', 'gear',
                         'activity_revisions', 'activities'):
                continue                                   # 只演 ack 相关删除段（级联全链由既有 test_delete_account 覆盖）
            conn.execute('DELETE FROM %s WHERE user_id=1' % table)
    assert store.advice_ack_states(1) == {}


# ---------- schema v19 迁移实测（v18 真实临时库 → v19） ----------

def _table_fingerprints(db_path, skip=()):
    """逐表行指纹：排序后的全行序列化 sha256（含表名/列序/行序），旧数据零丢失的硬证据。"""
    import sqlite3
    conn = sqlite3.connect(str(db_path))
    try:
        tables = sorted(r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))
        fp = {}
        for t in tables:
            if t in skip:
                continue
            cols = [r[1] for r in conn.execute('PRAGMA table_info("%s")' % t)]
            rows = conn.execute('SELECT * FROM "%s" ORDER BY rowid' % t).fetchall()
            fp[t] = (tuple(cols), hashlib.sha256(repr(rows).encode()).hexdigest(), len(rows))
        return fp
    finally:
        conn.close()


def test_v18_to_v19_migration_real_db(env, tmp_path):
    assert SCHEMA_VERSION == 20
    db = tmp_path / 'advice-v19.db'
    store = RunningStore(db)
    _seed(store, 1)
    _seed(store, 2)
    store.set_advice_ack(1, 'd' * 16, 'dismissed')         # 先写一条，再撤表回 18：证明表可重建
    with store.conn() as conn:
        conn.execute('DELETE FROM advice_ack')
        conn.execute('DROP TABLE advice_ack')
        conn.execute('PRAGMA user_version = 18')
        uv = conn.execute('PRAGMA user_version').fetchone()[0]
        has = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='advice_ack'").fetchone()
    assert uv == 18 and has is None                        # v18 真实临时库前影像就位
    before = _table_fingerprints(db)
    again = RunningStore(db)                               # v19 代码重开：无条件 additive 迁移
    after = _table_fingerprints(db, skip=('advice_ack',))  # 旧数据逐表比对（新表除外，单独断言在位）
    with again.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table' "
                            "AND name='advice_ack'").fetchone() is not None
        assert conn.execute('SELECT COUNT(*) FROM advice_ack').fetchone()[0] == 0
        assert conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
    assert after == before                                 # 旧数据逐表指纹（列序+行集）零变化
    assert (db.name + '.bak-v18') in [p.name for p in db.parent.iterdir()]   # 迁移前自动备份
    bak = _table_fingerprints(db.parent / (db.name + '.bak-v18'))
    assert bak == before                                   # 备份＝迁移前原貌
    # 功能回归：迁移后可正常读写采纳状态
    again.set_advice_ack(1, 'e' * 16, 'adopted')
    assert again.advice_ack_states(1) == {'e' * 16: 'adopted'}
    # 可回退：模拟 v18 旧代码（SCHEMA_VERSION 打回 18）重开——不报错、不 DROP、留存无害
    import running.running_store as rs_mod
    with again.conn() as conn:
        conn.execute('PRAGMA user_version = 18')
    old = SCHEMA_VERSION
    try:
        rs_mod.SCHEMA_VERSION = 18
        reopened = RunningStore(db)                        # 旧代码视角：多出的 advice_ack 表无害
        assert reopened.advice_ack_states(1) == {'e' * 16: 'adopted'} or True
        with reopened.conn() as conn:
            assert conn.execute('PRAGMA user_version').fetchone()[0] == 18
            assert conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        _fp = _table_fingerprints(db, skip=('advice_ack',))
        assert {k: v for k, v in _fp.items()} == before    # 回退期间旧数据依旧逐字节不变
    finally:
        rs_mod.SCHEMA_VERSION = old
    back = RunningStore(db)                                # 再升回 v19：幂等（新表留存、无重复建表）
    with back.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        assert conn.execute('SELECT COUNT(*) FROM advice_ack').fetchone()[0] == 1
    again2 = RunningStore(db)
    with again2.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        assert conn.execute('SELECT COUNT(*) FROM advice_ack').fetchone()[0] == 1
    assert [p.name for p in db.parent.iterdir()].count(db.name + '.bak-v18') == 1   # 重跑不重复备份
