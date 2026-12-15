"""P3 缺口批切片⑧ 入门动作视频库 契约测试（TDD red）。AGPL-3.0

覆盖：授权元数据 CRUD／到期自动下架（expired 不返回不播放）／hidden 软下架、
媒体安全（.. 穿越／绝对路径／符号链接逃逸／越界 → 404 且不泄露路径）、
就地 Range 流式（206/Content-Range/304）、只读零拷贝（源文件无修改、
DB 无视频字节、应用目录无外拷）、owner 隔离、旗标关 404 零行为变化、
schema v12 additive 迁移与回滚无损、无 LLM（不生成阈值/诊断/分数/新增证据）。
全程合成小视频夹具＋临时媒体根，零真实网络、零生产接触。
"""
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
from flask import Flask, g

from running import register_running
from running.running_store import RunningStore, SCHEMA_VERSION
from running.video_library import (
    ANGLE_LABELS, build_catalog_from_manifest, build_tree, entry_status,
    is_expired, normalize_entry, safe_media_path, visible_entries,
)

UTC = timezone.utc
VIDEO_BYTES = b'\x00\x00\x00\x20ftypmp42' + bytes(range(256)) * 8   # 合成小视频夹具（非真实素材拷贝）
MANIFEST = {
    'source_root': '/srv/poserun-video-library/示例素材',
    'authorization': '自制/书面授权（用户2026-11-23确认，肖像同意）',
    'entries': [
        {'title': '马克操', 'category': '第一周期动作库/技术训练',
         'rel_path': '第一周期动作库/技术训练/马克操.mp4', 'format': 'mp4'},
        {'title': '小马垫步', 'category': '第一周期动作库/技术训练',
         'rel_path': '第一周期动作库/技术训练/小马垫步.mp4', 'format': 'mp4'},
        {'title': 'IR测量方法', 'category': '(root)',
         'rel_path': 'IR测量方法.mov', 'format': 'mov'},
    ],
}


# ---------- 目录数据层：normalize_entry ----------

def test_normalize_entry_core_fields_and_server_id():
    e = normalize_entry({'title': '马克操', 'category': 'c', 'rel_path': 'a/b.mp4',
                         'format': 'mp4', 'angle': 'side', 'text_alt': '原地小步'})
    assert re.fullmatch(r'[0-9a-f]{32}', e['id']), 'id 须为服务端随机 32 hex'
    assert e['hidden'] is False and e['license_expiry'] is None
    assert e['angle'] == 'side' and e['text_alt'] == '原地小步'
    for bad in ({'category': 'c', 'rel_path': 'a.mp4'},        # 缺 title
                {'title': 't', 'rel_path': 'a.mp4'},           # 缺 category
                {'title': 't', 'category': 'c'}):              # 缺 rel_path
        with pytest.raises(ValueError):
            normalize_entry(bad)


def test_normalize_entry_rejects_traversal_and_bad_fields():
    for bad in ('../x.mp4', '/abs.mp4', 'a/../../b.mp4', 'a\\..\\b.mp4',
                'a//b.mp4', 'a/./b.mp4', '', 'a/b\n.mp4'):
        with pytest.raises(ValueError):
            normalize_entry({'title': 't', 'category': 'c', 'rel_path': bad})
    with pytest.raises(ValueError):
        normalize_entry({'title': 't', 'category': 'c', 'rel_path': 'a.mp4', 'angle': 'bogus'})
    with pytest.raises(ValueError):
        normalize_entry({'title': 't', 'category': 'c', 'rel_path': 'a.mp4', 'hidden': 'yes'})
    with pytest.raises(ValueError):
        normalize_entry({'title': 't', 'category': 'c', 'rel_path': 'a.mp4',
                         'license_expiry': '不是时间'})
    e = normalize_entry({'title': 't', 'category': 'c', 'rel_path': 'a.mp4',
                         'license_expiry': '2027-01-01T00:00:00Z'})
    assert e['license_expiry'].startswith('2027-01-01T00:00:00')


def test_angle_labels_cover_spec():
    assert set(ANGLE_LABELS) == {'side', 'front', 'back', 'top'}


# ---------- 目录数据层：manifest 导入（仅元数据） ----------

def test_build_catalog_from_manifest_metadata_only():
    catalog = build_catalog_from_manifest(MANIFEST)
    assert len(catalog) == 3
    ids = [e['id'] for e in catalog]
    assert len(set(ids)) == 3 and all(re.fullmatch(r'[0-9a-f]{32}', i) for i in ids)
    e0 = catalog[0]
    assert e0['title'] == '马克操' and e0['category'] == '第一周期动作库/技术训练'
    assert e0['rel_path'] == '第一周期动作库/技术训练/马克操.mp4' and e0['format'] == 'mp4'
    assert e0['source'] == MANIFEST['authorization'], 'manifest 授权作默认授权依据'
    assert e0['license_expiry'] is None, '未登记期限 → 不视为到期'
    with pytest.raises(ValueError):
        build_catalog_from_manifest({'entries': 'nope'})
    with pytest.raises(ValueError):
        build_catalog_from_manifest('nope')


# ---------- 到期自动下架 / hidden 软下架 / 树 ----------

def test_expiry_and_hidden_visibility():
    now = datetime(2026, 11, 24, tzinfo=UTC)
    mk = lambda **kw: normalize_entry(dict({'title': 't', 'category': 'c', 'rel_path': 'a.mp4'}, **kw))
    active = mk(title='活跃')
    expired = mk(title='已到期', license_expiry='2026-01-01T00:00:00+00:00')
    hidden = mk(title='下架', hidden=True)
    future = mk(title='未来到期', license_expiry='2027-01-01T00:00:00+00:00')
    assert is_expired(expired, now) is True
    assert is_expired(active, now) is False
    assert is_expired(future, now) is False
    assert entry_status(expired, now) == 'expired'
    assert entry_status(active, now) == 'active'
    visible = visible_entries([active, expired, hidden, future], now)
    assert [e['title'] for e in visible] == ['活跃', '未来到期']


def test_build_tree_structure_deterministic():
    entries = [
        normalize_entry({'title': 'B', 'category': '周期/技术训练', 'rel_path': 'b.mp4'}),
        normalize_entry({'title': 'A', 'category': '周期/技术训练', 'rel_path': 'a.mp4'}),
        normalize_entry({'title': 'C', 'category': '周期/力量训练/核心', 'rel_path': 'c.mp4'}),
        normalize_entry({'title': 'D', 'category': '(root)', 'rel_path': 'd.mov'}),
    ]
    tree = build_tree(entries)
    assert [n['category'] for n in tree] == ['(root)', '周期'], '顶层按路径排序'
    assert tree[0]['items'][0]['title'] == 'D'
    zh = tree[1]
    assert zh['items'] == []
    assert [n['category'] for n in zh['children']] == ['周期/力量训练', '周期/技术训练'], '按 Unicode 码点确定性排序'
    assert [e['title'] for e in zh['children'][1]['items']] == ['A', 'B'], '条目按 title 排序'
    assert [e['title'] for e in zh['children'][0]['children'][0]['items']] == ['C']
    assert build_tree([]) == []


# ---------- 媒体安全：safe_media_path containment ----------

def test_safe_media_path_containment(tmp_path):
    root = tmp_path / 'media'
    (root / 'cat').mkdir(parents=True)
    (root / 'cat' / 'ok.mp4').write_bytes(VIDEO_BYTES)
    outside = tmp_path / 'outside.mp4'
    outside.write_bytes(b'SECRET')
    assert safe_media_path(root, 'cat/ok.mp4') == (root / 'cat' / 'ok.mp4').resolve()
    for bad in ('../outside.mp4', '/etc/passwd', 'cat/../../outside.mp4', '', None,
                'cat', 'cat/./ok.mp4', 'cat/../ok.mp4', 'a\0b.mp4'):
        assert safe_media_path(root, bad) is None, bad
    (root / 'cat' / 'link.mp4').symlink_to(outside)
    assert safe_media_path(root, 'cat/link.mp4') is None, '符号链接逃逸必须拒绝'
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    (elsewhere / 'hidden.mp4').write_bytes(b'SECRET2')
    (root / 'cat' / 'dirlink').symlink_to(elsewhere, target_is_directory=True)
    assert safe_media_path(root, 'cat/dirlink/hidden.mp4') is None, '符号链接目录逃逸必须拒绝'
    assert safe_media_path(tmp_path / 'missing-root', 'a.mp4') is None, '媒体根不存在 → None'


# ---------- schema v12：video_asset 表（additive、owner 隔离） ----------

@pytest.fixture()
def store(tmp_path):
    return RunningStore(tmp_path / 'running.db')


def test_schema_v12_video_asset_table(store):
    assert SCHEMA_VERSION == 20
    conn = sqlite3.connect(str(store.path))
    try:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert 'video_asset' in tables
        cols = {r[1] for r in conn.execute('PRAGMA table_info(video_asset)')}
        assert {'id', 'user_id', 'category', 'title', 'rel_path', 'format', 'angle',
                'text_alt', 'source', 'author', 'consent_ref', 'license_expiry',
                'hidden', 'created_at'} <= cols
    finally:
        conn.close()


def test_schema_v11_to_v12_additive_migration_and_rollback(tmp_path):
    """v11 库（含视频数据）重置 user_version=11（模拟 v11 代码回滚）→ 当前代码重开
    幂等迁移到 v12：表留存、数据无损、绝不 DROP。"""
    db = str(tmp_path / 'migrate.db')
    s = RunningStore(db)
    row = s.add_video_asset(1, {'title': 't', 'category': 'c', 'rel_path': 'a.mp4'})
    conn = sqlite3.connect(db)
    conn.execute('PRAGMA user_version = 11')   # 模拟回滚到 v11 代码（不迁移、不 DROP）
    conn.commit()
    tables_before = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    RunningStore(db)   # 当前代码重开 → 幂等迁移
    conn = sqlite3.connect(db)
    assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
    tables_after = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables_before <= tables_after, '只增不删：不得 DROP 任何表'
    assert conn.execute('SELECT COUNT(*) FROM video_asset').fetchone()[0] == 1
    assert conn.execute('SELECT title FROM video_asset WHERE id=?', (row['id'],)).fetchone()[0] == 't'
    conn.close()


# ---------- store CRUD：owner 隔离、到期自动下架、hidden ----------

def test_video_asset_crud_owner_scoped(store):
    a = store.add_video_asset(1, {'title': '马克操', 'category': 'c', 'rel_path': 'a.mp4',
                                  'angle': 'side', 'text_alt': '原地小步',
                                  'source': '自制', 'author': '教练组', 'consent_ref': '书面同意'})
    assert a['status'] == 'active' and a['hidden'] is False
    assert a['source'] == '自制' and a['consent_ref'] == '书面同意'
    assert store.video_asset(1, a['id'])['title'] == '马克操'
    assert store.video_asset(2, a['id']) is None, 'owner 隔离：他人不可读'
    assert store.video_assets(2) == []
    e = store.add_video_asset(1, {'title': '旧', 'category': 'c', 'rel_path': 'b.mp4',
                                  'license_expiry': '2026-01-01T00:00:00+00:00'})
    assert e['status'] == 'expired'
    assert store.video_asset(1, e['id']) is None, '到期自动下架：不返回'
    assert [r['title'] for r in store.video_assets(1)] == ['马克操']
    h = store.add_video_asset(1, {'title': '隐', 'category': 'c', 'rel_path': 'c.mp4'})
    assert store.set_video_hidden(1, h['id'], True) is not None
    assert store.video_asset(1, h['id']) is None, 'hidden 软下架：不返回'
    assert store.set_video_hidden(1, h['id'], False) is not None
    assert store.video_asset(1, h['id']) is not None, '恢复后重新可见'
    assert store.set_video_hidden(1, 'nonexistent', True) is None


def test_import_video_catalog_idempotent(store):
    added, skipped = store.import_video_catalog(1, build_catalog_from_manifest(MANIFEST))
    assert (added, skipped) == (3, 0)
    added2, skipped2 = store.import_video_catalog(1, build_catalog_from_manifest(MANIFEST))
    assert (added2, skipped2) == (0, 3), '同 owner 同 rel_path 幂等跳过'
    assert len(store.video_assets(1)) == 3
    added3, _ = store.import_video_catalog(2, build_catalog_from_manifest(MANIFEST))
    assert added3 == 3, 'owner 隔离：他人导入互不影响'


def test_zero_copy_no_video_bytes_in_db(store):
    store.add_video_asset(1, {'title': 't', 'category': 'c', 'rel_path': 'a.mp4'})
    raw = store.path.read_bytes()
    assert VIDEO_BYTES not in raw, '只存元数据：DB 不得含视频字节'
    assert b'ftypmp42' not in raw


# ---------- API：旗标门控 / 目录 / 详情 / 流式 / 安全 / 只读零拷贝 ----------

@pytest.fixture()
def env(tmp_path):
    media = tmp_path / 'media'
    (media / '第一周期动作库' / '技术训练').mkdir(parents=True)
    (media / '第一周期动作库' / '技术训练' / '马克操.mp4').write_bytes(VIDEO_BYTES)
    (tmp_path / 'outside.mp4').write_bytes(b'SECRET-OUTSIDE')
    app = Flask(__name__, static_folder='../../static', static_url_path='')
    app.config['TESTING'] = True
    uid = [None]

    @app.before_request
    def user():
        if uid[0] is not None:
            g.current_user = {'id': uid[0]}

    register_running(app, data_dir=tmp_path / 'data')
    app._test_uid = uid
    app.config['VIDEO_LIBRARY_ROOT'] = str(media)
    return app, RunningStore((tmp_path / 'data') / 'running.db'), tmp_path


def _login(app, uid):
    app._test_uid[0] = uid
    return app.test_client()


def _tamper_rel(store, uid, vid, rel_path):
    """模拟 DB 被篡改（绕过注册校验）：直接改 rel_path，验证媒体服务兜底 containment。"""
    with store.conn() as conn:
        conn.execute('UPDATE video_asset SET rel_path=? WHERE user_id=? AND id=?',
                     (rel_path, uid, vid))


def test_flag_default_off_zero_behavior(env):
    app, store, _ = env
    assert app.config['VIDEO_LIBRARY_ENABLED'] is False
    store.add_video_asset(1, {'title': 't', 'category': 'c',
                              'rel_path': '第一周期动作库/技术训练/马克操.mp4'})
    c = _login(app, 1)
    assert c.get('/api/running/videos').status_code == 404
    assert c.get('/api/running/video/abc').status_code == 404
    assert c.get('/api/running/video/abc/stream').status_code == 404
    assert c.get('/videos').status_code == 404, '旗标关＝页面 404'
    assert c.get('/api/running/dashboard').get_json()['video_library_enabled'] is False
    # 其他功能不受影响（零行为变化）
    assert c.get('/api/running/activities').status_code == 200
    assert c.get('/api/running/dashboard').status_code == 200


def test_anonymous_video_401(env):
    app, _, _ = env
    app.config['VIDEO_LIBRARY_ENABLED'] = True
    assert app.test_client().get('/api/running/videos').status_code == 401
    assert app.test_client().get('/api/running/video/x/stream').status_code == 401


def test_video_catalog_api_visible_only(env):
    app, store, _ = env
    app.config['VIDEO_LIBRARY_ENABLED'] = True
    store.add_video_asset(1, {'title': '马克操', 'category': '第一周期动作库/技术训练',
                              'rel_path': '第一周期动作库/技术训练/马克操.mp4', 'format': 'mp4',
                              'angle': 'side', 'text_alt': '原地小步快速交替'})
    store.add_video_asset(1, {'title': '旧', 'category': '第一周期动作库/技术训练',
                              'rel_path': '第一周期动作库/技术训练/马克操.mp4',
                              'license_expiry': '2026-01-01T00:00:00+00:00'})
    c = _login(app, 1)
    r = c.get('/api/running/videos')
    assert r.status_code == 200
    body = r.get_json()
    assert body['enabled'] is True and body['count'] == 1, '到期条目不进目录'
    assert body['tree'][0]['category'] == '第一周期动作库'
    child = body['tree'][0]['children'][0]
    assert child['category'] == '第一周期动作库/技术训练'
    item = child['items'][0]
    assert item['title'] == '马克操' and item['status'] == 'active'
    assert item['angle'] == 'side' and item['text_alt'] == '原地小步快速交替'
    # 无 LLM：不生成阈值/诊断/分数/新增证据字段
    for key in ('score', 'diagnosis', 'threshold', 'evidence'):
        assert key not in body and key not in item
    # 页面开
    assert c.get('/videos').status_code == 200
    assert b'videoMount' in c.get('/videos').data


def test_video_detail_and_stream_range(env):
    app, store, _ = env
    app.config['VIDEO_LIBRARY_ENABLED'] = True
    row = store.add_video_asset(1, {'title': '马克操', 'category': 'c',
                                    'rel_path': '第一周期动作库/技术训练/马克操.mp4',
                                    'format': 'mp4', 'text_alt': '文字替代内容'})
    c = _login(app, 1)
    r = c.get('/api/running/video/' + row['id'])
    assert r.status_code == 200
    v = r.get_json()['video']
    assert v['text_alt'] == '文字替代内容' and v['status'] == 'active'
    r = c.get('/api/running/video/' + row['id'] + '/stream')
    assert r.status_code == 200
    assert r.data == VIDEO_BYTES, '就地流式：字节与源一致'
    assert r.headers.get('ETag')
    assert r.headers.get('Content-Type') == 'video/mp4'
    r2 = c.get('/api/running/video/' + row['id'] + '/stream',
               headers={'Range': 'bytes=0-3'})
    assert r2.status_code == 206
    assert r2.data == VIDEO_BYTES[:4]
    assert r2.headers['Content-Range'] == 'bytes 0-3/%d' % len(VIDEO_BYTES)
    r3 = c.get('/api/running/video/' + row['id'] + '/stream',
               headers={'If-None-Match': r.headers['ETag']})
    assert r3.status_code == 304, '条件请求：ETag 命中 → 304'
    # 不存在 id → 404
    assert c.get('/api/running/video/nonexistent').status_code == 404
    assert c.get('/api/running/video/nonexistent/stream').status_code == 404


def test_expired_detail_and_stream_404(env):
    app, store, _ = env
    app.config['VIDEO_LIBRARY_ENABLED'] = True
    row = store.add_video_asset(1, {'title': '旧', 'category': 'c',
                                    'rel_path': '第一周期动作库/技术训练/马克操.mp4',
                                    'license_expiry': '2026-01-01T00:00:00+00:00'})
    c = _login(app, 1)
    assert c.get('/api/running/video/' + row['id']).status_code == 404, '到期不返回'
    r = c.get('/api/running/video/' + row['id'] + '/stream')
    assert r.status_code == 404, '到期不播放'
    assert VIDEO_BYTES not in r.data


def test_stream_traversal_symlink_absolute_rejected_no_leak(env):
    app, store, tmp_path = env
    app.config['VIDEO_LIBRARY_ENABLED'] = True
    row = store.add_video_asset(1, {'title': 't', 'category': 'c',
                                    'rel_path': '第一周期动作库/技术训练/马克操.mp4'})
    c = _login(app, 1)
    media = Path(app.config['VIDEO_LIBRARY_ROOT'])
    (media / '第一周期动作库' / '技术训练' / 'link.mp4').symlink_to(
        tmp_path / 'outside.mp4')
    for bad in ('../outside.mp4', '/etc/passwd',
                '第一周期动作库/技术训练/../../outside.mp4',
                '第一周期动作库/技术训练/link.mp4',
                '第一周期动作库/技术训练/missing.mp4'):
        _tamper_rel(store, 1, row['id'], bad)
        r = c.get('/api/running/video/' + row['id'] + '/stream')
        assert r.status_code == 404, bad
        assert b'SECRET-OUTSIDE' not in r.data, '越界内容不得外泄：' + bad
        assert b'outside.mp4' not in r.data and b'/etc/passwd' not in r.data, \
            '404 不泄露路径：' + bad


def test_stream_owner_isolation(env):
    app, store, _ = env
    app.config['VIDEO_LIBRARY_ENABLED'] = True
    row = store.add_video_asset(1, {'title': 't', 'category': 'c',
                                    'rel_path': '第一周期动作库/技术训练/马克操.mp4'})
    # 注意：_login 改写共享 uid，每个请求前重新登录对应身份
    assert _login(app, 1).get('/api/running/video/' + row['id'] + '/stream').status_code == 200
    assert _login(app, 2).get('/api/running/video/' + row['id'] + '/stream').status_code == 404
    assert _login(app, 2).get('/api/running/video/' + row['id']).status_code == 404
    assert _login(app, 2).get('/api/running/videos').get_json()['count'] == 0


def test_stream_read_only_zero_copy(env):
    app, store, tmp_path = env
    app.config['VIDEO_LIBRARY_ENABLED'] = True
    media_file = Path(app.config['VIDEO_LIBRARY_ROOT']) / '第一周期动作库' / '技术训练' / '马克操.mp4'
    before = media_file.read_bytes()
    mtime_before = media_file.stat().st_mtime_ns
    row = store.add_video_asset(1, {'title': 't', 'category': 'c',
                                    'rel_path': '第一周期动作库/技术训练/马克操.mp4'})
    c = _login(app, 1)
    c.get('/api/running/video/' + row['id'] + '/stream')
    c.get('/api/running/video/' + row['id'] + '/stream', headers={'Range': 'bytes=10-20'})
    assert media_file.read_bytes() == before, '源文件不得被修改'
    assert media_file.stat().st_mtime_ns == mtime_before, '源文件 mtime 不得变化'
    # 不向外拷贝：应用数据目录（DB/夹具外）无任何文件含视频字节
    for p in (tmp_path / 'data').rglob('*'):
        if p.is_file():
            assert VIDEO_BYTES not in p.read_bytes(), '视频字节被外拷到 ' + str(p)
    # 媒体根内未新增文件（就地读取，零拷贝）
    media = Path(app.config['VIDEO_LIBRARY_ROOT'])
    assert {p.name for p in media.rglob('*') if p.is_file()} == {'马克操.mp4'}
