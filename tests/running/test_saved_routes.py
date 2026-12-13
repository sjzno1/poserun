"""P2 缺口第二切片 RED：收藏路线（saved_routes）后端合同。

范围：schema v6 additive saved_routes 表；POST/GET/DELETE /api/running/routes；
SAVED_ROUTES_ENABLED 默认关 → 404；轨迹快照收藏（源活动软删后快照仍可见）；
仅本人隔离；名称 ≤80 字；无轨迹活动拒绝收藏；dashboard/track 带开关字段。
真实 Flask test_client + 真实临时库；不 mock HTTP、不 mock 渲染。
"""
import io

import pytest

from running.preview import create_app
from running import running_store
from running.running_store import RunningStore


def gpx_bytes(n=40, lat0=31.20, lon0=121.50, ele=True):
    pts = []
    for i in range(n):
        ele_tag = '<ele>%.1f</ele>' % (10 + i * 0.5) if ele else ''
        pts.append('<trkpt lat="%.6f" lon="%.6f">%s<time>2026-11-16T00:%02d:00Z</time></trkpt>'
                   % (lat0 + i * 0.0001, lon0 + i * 0.0001, ele_tag, i))
    return ('<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1">'
            '<trk><name>路线轨迹</name><trkseg>' + ''.join(pts) + '</trkseg></trk></gpx>').encode()


def expected_gain(n=40):
    """parse_gpx 按原始 .1f 序列化值累计正增量（与解析器同口径）。"""
    eles = [float('%.1f' % (10 + i * 0.5)) for i in range(n)]
    return round(sum(b - a for a, b in zip(eles, eles[1:]) if b > a), 3)


@pytest.fixture()
def web(tmp_path):
    app = create_app(tmp_path)
    app.config['TRACK_MAP_ENABLED'] = True
    app.config['SAVED_ROUTES_ENABLED'] = True
    app.config['MANUAL_ENTRY_ENABLED'] = True
    client = app.test_client()
    auth = app.extensions['poserun_auth']

    def register(name):
        user, err = auth.register_user(name, 'pw-123456', '收藏测试跑者')
        assert not err
        return auth.create_token(user), user['id']

    return app, client, register


def auth(token):
    return {'Authorization': 'Bearer ' + token}


def import_track(client, token, data=None):
    resp = client.post('/api/running/activities/import',
                       data={'file': (io.BytesIO(data or gpx_bytes()), 'route.gpx')},
                       headers=auth(token), content_type='multipart/form-data')
    assert resp.status_code in (200, 201), resp.get_data(as_text=True)
    return resp.get_json()


def save_route(client, token, activity_id, name='世纪公园环线'):
    return client.post('/api/running/routes',
                       json={'activity_id': activity_id, 'name': name}, headers=auth(token))


# ---------- 开关门：默认关 → 全 404 ----------

def test_flag_default_off_all_404(tmp_path):
    app = create_app(tmp_path)
    assert app.config['SAVED_ROUTES_ENABLED'] is False
    client = app.test_client()
    authm = app.extensions['poserun_auth']
    user, err = authm.register_user('offuser', 'pw-123456', '默认关')
    assert not err
    token = authm.create_token(user)
    aid = import_track(client, token)['activity']['id']
    assert client.post('/api/running/routes', json={'activity_id': aid, 'name': 'x'},
                       headers=auth(token)).status_code == 404
    assert client.get('/api/running/routes', headers=auth(token)).status_code == 404
    assert client.get('/api/running/routes/1', headers=auth(token)).status_code == 404
    assert client.delete('/api/running/routes/1', headers=auth(token)).status_code == 404
    assert client.get('/saved-routes').status_code == 404


def test_dashboard_and_track_expose_flag(web):
    app, client, register = web
    token, _ = register('flaguser')
    dash = client.get('/api/running/dashboard', headers=auth(token)).get_json()
    assert dash['saved_routes_enabled'] is True
    aid = import_track(client, token)['activity']['id']
    track = client.get('/api/running/activities/%d/track' % aid, headers=auth(token)).get_json()
    assert track['saved_routes_enabled'] is True
    app.config['SAVED_ROUTES_ENABLED'] = False
    dash = client.get('/api/running/dashboard', headers=auth(token)).get_json()
    assert dash['saved_routes_enabled'] is False
    track = client.get('/api/running/activities/%d/track' % aid, headers=auth(token)).get_json()
    assert track['saved_routes_enabled'] is False


# ---------- schema v6：additive、不丢数据 ----------

def test_schema_v6_additive_saved_routes(web):
    app, client, register = web
    token, uid = register('schemauser')
    store = app.extensions['running_store']
    assert running_store.SCHEMA_VERSION == 19
    with store.conn() as conn:
        version = conn.execute('PRAGMA user_version').fetchone()[0]
        cols = {r[1] for r in conn.execute('PRAGMA table_info(saved_routes)')}
    assert version == running_store.SCHEMA_VERSION
    assert {'id', 'user_id', 'name', 'source_activity_id', 'points_json',
            'distance_m', 'elevation_gain_m', 'created_at'} <= cols


def test_v5_to_v6_migration_keeps_existing_data(tmp_path):
    db = str(tmp_path / 'v5.db')
    store = RunningStore(db)
    with store.conn() as conn:
        conn.execute('DROP TABLE saved_routes')
        conn.execute('PRAGMA user_version = 5')
    row, _ = store.add(1, {'start_time': '2026-11-10T07:00:00+08:00', 'sport': 'running',
                           'distance_m': 5000, 'duration_s': 1800, 'source': 'gpx',
                           'file_sha256': 'legacy-sha'})
    aid = row['id']
    points = [{'lat': 31.2, 'lon': 121.5, 'ele': 10.0}, {'lat': 31.21, 'lon': 121.51, 'ele': 12.0}]
    store.save_track(1, aid, points)
    # v9 代码重开 v5 库：additive 迁移补建 saved_routes＋activity_metrics＋zone_thresholds＋sync_state 自动同步列，旧数据零丢失
    again = RunningStore(db)
    with again.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == running_store.SCHEMA_VERSION
        assert conn.execute('SELECT COUNT(*) FROM activities').fetchone()[0] == 1
        assert conn.execute('SELECT COUNT(*) FROM activity_tracks').fetchone()[0] == 1
        assert conn.execute('SELECT COUNT(*) FROM saved_routes').fetchone()[0] == 0
    assert again.activity_track(1, aid)['point_count'] == 2
    rid = again.save_route(1, '旧库路线', aid, points)['id']
    assert again.route(1, rid)['name'] == '旧库路线'
    assert again.route(1, rid)['points'] == points


def test_migration_contains_no_drop():
    import inspect
    import re
    src = inspect.getsource(running_store)
    assert re.search(r'DROP\s+(TABLE|INDEX|VIEW|TRIGGER)', src, re.I) is None
    assert 'CREATE TABLE IF NOT EXISTS saved_routes' in running_store.BASE_SCHEMA
    assert running_store.SCHEMA_VERSION == 19


# ---------- 收藏合同 ----------

def test_save_route_snapshot_fields(web):
    app, client, register = web
    token, uid = register('saveuser')
    imported = import_track(client, token)
    aid = imported['activity']['id']
    track = client.get('/api/running/activities/%d/track' % aid, headers=auth(token)).get_json()['track']
    resp = save_route(client, token, aid)
    assert resp.status_code == 201, resp.get_data(as_text=True)
    route = resp.get_json()['route']
    assert route['name'] == '世纪公园环线'
    assert route['source_activity_id'] == aid
    assert route['point_count'] == track['point_count']
    assert route['distance_m'] == imported['activity']['distance_m']
    assert route['elevation_gain_m'] == imported['activity']['elevation_gain_m']
    detail = client.get('/api/running/routes/%d' % route['id'], headers=auth(token)).get_json()['route']
    assert detail['points'] == track['points']
    listed = client.get('/api/running/routes', headers=auth(token)).get_json()['routes']
    assert len(listed) == 1
    assert listed[0]['id'] == route['id']
    assert listed[0]['point_count'] == route['point_count']


def test_save_validation(web):
    app, client, register = web
    token, uid = register('valuser')
    aid = import_track(client, token)['activity']['id']
    assert save_route(client, token, aid, name='').status_code == 400
    assert save_route(client, token, aid, name='   ').status_code == 400
    assert save_route(client, token, aid, name='名' * 81).status_code == 400
    assert client.post('/api/running/routes', json={'name': '无活动'},
                       headers=auth(token)).status_code == 400
    assert client.post('/api/running/routes', json={'activity_id': aid},
                       headers=auth(token)).status_code == 400
    assert client.post('/api/running/routes', json=[1, 2],
                       headers=auth(token)).status_code == 400
    ok = save_route(client, token, aid, name='名' * 80)
    assert ok.status_code == 201


def test_save_requires_track_and_existing_activity(web):
    app, client, register = web
    token, uid = register('notrack')
    manual = client.post('/api/running/activities',
                         json={'start_time': '2026-11-15T07:00:00+08:00', 'sport': 'running',
                               'distance_km': 5, 'duration_min': 30}, headers=auth(token))
    assert manual.status_code == 201
    mid = manual.get_json()['activity']['id']
    resp = save_route(client, token, mid)
    assert resp.status_code == 400
    assert '轨迹' in resp.get_json()['error']
    assert save_route(client, token, 99999).status_code == 404


def test_device_source_save_allowed_patch_still_403(web):
    app, client, register = web
    token, uid = register('devuser')
    aid = import_track(client, token)['activity']['id']
    resp = save_route(client, token, aid, name='设备路线')
    assert resp.status_code == 201
    patch = client.patch('/api/running/activities/%d' % aid,
                         json={'notes': 'x'}, headers=auth(token))
    assert patch.status_code == 403


def test_snapshot_survives_source_soft_delete(web):
    app, client, register = web
    token, uid = register('snapuser')
    aid = import_track(client, token)['activity']['id']
    rid = save_route(client, token, aid, name='快照路线').get_json()['route']['id']
    assert client.delete('/api/running/activities/%d' % aid, headers=auth(token)).status_code == 200
    assert client.get('/api/running/activities/%d/track' % aid,
                      headers=auth(token)).status_code == 404
    detail = client.get('/api/running/routes/%d' % rid, headers=auth(token))
    assert detail.status_code == 200
    route = detail.get_json()['route']
    assert route['source_activity_id'] == aid
    assert route['point_count'] >= 2
    listed = client.get('/api/running/routes', headers=auth(token)).get_json()['routes']
    assert [r['id'] for r in listed] == [rid]


def test_delete_route_own_only(web):
    app, client, register = web
    token, uid = register('deluser')
    aid = import_track(client, token)['activity']['id']
    rid = save_route(client, token, aid).get_json()['route']['id']
    assert client.delete('/api/running/routes/99999', headers=auth(token)).status_code == 404
    resp = client.delete('/api/running/routes/%d' % rid, headers=auth(token))
    assert resp.status_code == 200
    assert resp.get_json()['deleted'] is True
    assert client.get('/api/running/routes/%d' % rid, headers=auth(token)).status_code == 404
    assert client.get('/api/running/routes', headers=auth(token)).get_json()['routes'] == []
    assert client.get('/api/running/activities/%d/track' % aid,
                      headers=auth(token)).status_code == 200


def test_owner_isolation(web):
    app, client, register = web
    ta, ua = register('ownera')
    tb, ub = register('ownerb')
    aid = import_track(client, ta)['activity']['id']
    rid = save_route(client, ta, aid, name='A 的路线').get_json()['route']['id']
    assert client.get('/api/running/routes/%d' % rid, headers=auth(tb)).status_code == 404
    assert client.delete('/api/running/routes/%d' % rid, headers=auth(tb)).status_code == 404
    assert client.get('/api/running/routes', headers=auth(tb)).get_json()['routes'] == []
    forged = client.post('/api/running/routes',
                         json={'activity_id': aid, 'name': '伪造', 'user_id': ua}, headers=auth(tb))
    assert forged.status_code in (400, 404)
    assert client.get('/api/running/routes', headers=auth(ta)).get_json()['routes'][0]['name'] == 'A 的路线'
    oaid = import_track(client, tb, gpx_bytes(lat0=39.90))['activity']['id']
    orid = save_route(client, tb, oaid, name='B 的路线').get_json()['route']['id']
    assert client.get('/api/running/routes/%d' % orid, headers=auth(ta)).status_code == 404


def test_anonymous_401(web):
    app, client, register = web
    assert client.get('/api/running/routes').status_code == 401
    assert client.post('/api/running/routes', json={}).status_code == 401
    assert client.delete('/api/running/routes/1').status_code == 401


def test_multiple_routes_same_activity(web):
    app, client, register = web
    token, uid = register('multi')
    aid = import_track(client, token)['activity']['id']
    r1 = save_route(client, token, aid, name='路线一')
    r2 = save_route(client, token, aid, name='路线二')
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.get_json()['route']['id'] != r2.get_json()['route']['id']
    listed = client.get('/api/running/routes', headers=auth(token)).get_json()['routes']
    assert len(listed) == 2


def test_no_ele_route_snapshot(web):
    app, client, register = web
    token, uid = register('noele')
    imported = import_track(client, token, gpx_bytes(ele=False))
    assert imported['activity']['elevation_gain_m'] is None
    aid = imported['activity']['id']
    rid = save_route(client, token, aid, name='无海拔路线').get_json()['route']['id']
    detail = client.get('/api/running/routes/%d' % rid, headers=auth(token)).get_json()['route']
    assert detail['elevation_gain_m'] is None
    assert all(p.get('ele') is None for p in detail['points'])


def test_elevation_gain_matches_parser(web):
    app, client, register = web
    token, uid = register('gainuser')
    imported = import_track(client, token, gpx_bytes(n=30))
    assert imported['activity']['elevation_gain_m'] == expected_gain(30)
    aid = imported['activity']['id']
    rid = save_route(client, token, aid, name='爬升路线').get_json()['route']['id']
    detail = client.get('/api/running/routes/%d' % rid, headers=auth(token)).get_json()['route']
    assert detail['elevation_gain_m'] == expected_gain(30)


def test_user_delete_cleans_routes(web):
    app, client, register = web
    token, uid = register('goneuser')
    aid = import_track(client, token)['activity']['id']
    save_route(client, token, aid, name='随用户删除')
    store = app.extensions['running_store']
    app.extensions['poserun_auth'].delete_user(uid)
    with store.conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM saved_routes WHERE user_id=?', (uid,)).fetchone()[0] == 0
        assert conn.execute('SELECT COUNT(*) FROM activities WHERE user_id=?', (uid,)).fetchone()[0] == 0