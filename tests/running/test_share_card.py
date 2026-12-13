# -*- coding: utf-8 -*-
"""④脱敏图片分享卡（bounded 首刀）后端契约测试。AGPL-3.0

锁定：字段白名单（日期/距离/时长/均配/来源）、缺测显「缺测」不插算不填 0、
时区（默认北京＋显示时区、跨日边界、非法时区 400）、确定性字节输出、
A/B 同名同 FIT 同时间隔离、匿名 401、旗标默认关 404、demo 拒生成、
无坐标/文件名/EXIF/用户 ID/账号名/notes/sha 泄漏、无新表无 schema 变更、
生成过程零写库（无状态）。
"""
import sqlite3
from datetime import datetime, timezone
from xml.etree import ElementTree

import pytest

from running.preview import create_app
from running.running_store import SCHEMA_VERSION
from running.share_card import (MISSING, render_share_card_svg, share_card_fields)
from running.weekly_report import DEFAULT_ZONE

PASSWORD = 'Synthetic-local-only'
GPX = ('<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1" creator="t">'
       '<trk><name>secret-device-name</name><trkseg>'
       '<trkpt lat="31.2304" lon="121.4737"><ele>4</ele><time>2026-11-23T23:30:00Z</time></trkpt>'
       '<trkpt lat="31.2314" lon="121.4747"><ele>6</ele><time>2026-11-23T23:40:00Z</time></trkpt>'
       '</trkseg></trk></gpx>').encode()

PRIVATE = {
    'id': 424242, 'user_id': 777, 'start_time': '2026-11-23T23:30:00+00:00',
    'sport': 'running', 'distance_m': 10000.0, 'duration_s': 3000.0,
    'avg_hr': 151.0, 'elevation_gain_m': 88.0, 'source': 'fit',
    'device': 'Forerunner 955 SECRET-DEVICE', 'file_sha256': 'deadbeefcafe0123456789abcdef',
    'garmin_activity_id': '987654321', 'notes': 'PRIVATE-NOTE-秘密备注<script>alert(1)</script>',
    'deleted_at': None, 'imported_at': '2026-11-24T00:00:00+00:00',
}


def _activity(**over):
    a = dict(PRIVATE)
    a.update(over)
    return a


# ---------- 纯函数：白名单 ----------

def test_fields_whitelist_values():
    f = share_card_fields(_activity())
    assert f['date'] == '2026-11-24'  # 北京次日，不公开出发时分
    assert f['zone'] == DEFAULT_ZONE == 'Asia/Shanghai'
    assert f['distance'] == '10.00 km'
    assert f['duration'] == '50 分'
    assert f['pace'] == '5′00″/km'
    assert f['source'] == '设备导入 · 未核验'


def test_svg_contains_only_whitelist():
    svg = render_share_card_svg(_activity())
    for want in ('2026-11-24', 'Asia/Shanghai', '10.00 km', '50 分', '5′00″/km', '设备导入 · 未核验'):
        assert want in svg, want
    for leak in ('PRIVATE-NOTE', '秘密备注', 'SECRET-DEVICE', 'Forerunner', 'deadbeefcafe',
                 '987654321', 'secret-device-name', '31.2304', '121.4737', '31.2314',
                 'runner', 'user_id', '777', '424242', '151', '88.0', '<script', '<image',
                 'xlink:href', 'EXIF', 'exif'):
        assert leak not in svg, '泄漏: ' + leak
    # 唯一 http 引用只能是 SVG 命名空间
    assert svg.count('http') == 1 and 'http://www.w3.org/2000/svg' in svg
    # 合法 XML＋role=img＋文字替代
    root = ElementTree.fromstring(svg)
    assert root.attrib.get('role') == 'img'
    ns = '{http://www.w3.org/2000/svg}'
    assert root.find(ns + 'title') is not None and root.find(ns + 'desc') is not None
    assert '10.00 km' in root.find(ns + 'desc').text


@pytest.mark.parametrize('zone', ['Asia/Shanghai', 'America/New_York'])
def test_svg_does_not_disclose_start_time_within_local_day(zone):
    # 同一天、同指标，仅出发时间不同：可见文字和 SVG 元数据都不可区分。
    first = _activity(start_time='2026-11-23T23:30:00Z')
    later = _activity(start_time='2026-11-23T23:59:59Z')
    assert render_share_card_svg(first, zone) == render_share_card_svg(later, zone)


def test_svg_deterministic_bytes():
    a = _activity()
    assert render_share_card_svg(a) == render_share_card_svg(a)
    assert render_share_card_svg(a).encode('utf-8') == render_share_card_svg(dict(a)).encode('utf-8')


def test_manual_source_label():
    assert share_card_fields(_activity(source='manual'))['source'] == '手工记录 · 未核验'
    for src in ('fit', 'gpx', 'tcx'):
        assert share_card_fields(_activity(source=src))['source'] == '设备导入 · 未核验'


# ---------- 纯函数：缺测不插算不填 0 ----------

def test_missing_distance_no_pace():
    f = share_card_fields(_activity(distance_m=None))
    assert f['distance'] == MISSING and f['pace'] == MISSING
    svg = render_share_card_svg(_activity(distance_m=None))
    assert '0.00 km' not in svg and svg.count(MISSING) >= 2


def test_missing_duration_no_total_no_pace():
    f = share_card_fields(_activity(duration_s=None))
    assert f['duration'] == MISSING and f['pace'] == MISSING
    assert f['distance'] == '10.00 km'  # 距离仍如实呈现


def test_all_missing():
    f = share_card_fields(_activity(distance_m=None, duration_s=None))
    assert f['distance'] == f['duration'] == f['pace'] == MISSING
    svg = render_share_card_svg(_activity(distance_m=None, duration_s=None))
    assert '0.00' not in svg and '0′' not in svg


def test_zero_distance_no_divzero():
    f = share_card_fields(_activity(distance_m=0.0))
    assert f['distance'] == '0.00 km' and f['pace'] == MISSING


def test_hour_duration_format():
    assert share_card_fields(_activity(duration_s=3900.0))['duration'] == '1 时 5 分'


# ---------- 纯函数：时区 ----------

def test_timezone_new_york_and_label():
    f = share_card_fields(_activity(), zone='America/New_York')
    assert f['date'] == '2026-11-23' and f['zone'] == 'America/New_York'
    assert 'America/New_York' in render_share_card_svg(_activity(), zone='America/New_York')


def test_invalid_timezone_raises():
    with pytest.raises(Exception):
        share_card_fields(_activity(), zone='Not/AZone')


def test_naive_start_rejected():
    with pytest.raises(ValueError):
        share_card_fields(_activity(start_time='2026-11-23T23:30:00'))


def test_demo_source_rejected():
    with pytest.raises(ValueError):
        share_card_fields(_activity(source='demo'))


# ---------- 路由：旗标/鉴权/隔离 ----------

@pytest.fixture()
def app(tmp_path):
    application = create_app(tmp_path)
    auth = application.extensions['poserun_auth']
    ids = {}
    for name in ('share_a', 'share_b'):
        user, err = auth.register_user(name, PASSWORD, '分享卡同名')
        assert not err
        ids[name] = user['id']
    application.config['TEST_IDS'] = ids
    application.config['MANUAL_ENTRY_ENABLED'] = True
    return application


def _login(client, name):
    r = client.post('/api/auth/login', json={'username': name, 'password': PASSWORD})
    assert r.status_code == 200
    return {'Authorization': 'Bearer ' + r.get_json()['token']}


def _manual(client, headers, km, minutes, start='2026-11-23T23:30:00Z', notes=None):
    body = {'start_time': start, 'distance_km': km, 'duration_min': minutes}
    if notes is not None:
        body['notes'] = notes
    r = client.post('/api/running/activities', json=body, headers=headers)
    assert r.status_code == 201, r.get_json()
    return r.get_json()['activity']


def _import_gpx(client, headers):
    import io
    r = client.post('/api/running/activities/import',
                    data={'file': (io.BytesIO(GPX), 'secret-device-name.gpx')},
                    content_type='multipart/form-data', headers=headers)
    assert r.status_code == 201, r.get_json()
    return r.get_json()['activity']


def test_flag_default_off_404_and_activities_flag(app):
    client = app.test_client()
    ha = _login(client, 'share_a')
    a = _manual(client, ha, 10, 50)
    assert app.config['SHARE_CARD_ENABLED'] is False
    r = client.get('/api/running/activities/%d/share-card' % a['id'], headers=ha)
    assert r.status_code == 404
    listing = client.get('/api/running/activities', headers=ha).get_json()
    assert listing['share_card_enabled'] is False


def test_anonymous_401_even_flag_on(app):
    app.config['SHARE_CARD_ENABLED'] = True
    client = app.test_client()
    ha = _login(client, 'share_a')
    a = _manual(client, ha, 10, 50)
    r = client.get('/api/running/activities/%d/share-card' % a['id'])
    assert r.status_code == 401


def test_owner_download_svg_headers(app):
    app.config['SHARE_CARD_ENABLED'] = True
    client = app.test_client()
    ha = _login(client, 'share_a')
    a = _manual(client, ha, 10, 50, notes='PRIVATE-NOTE-路由')
    r = client.get('/api/running/activities/%d/share-card' % a['id'], headers=ha)
    assert r.status_code == 200
    assert r.content_type.startswith('image/svg+xml')
    assert 'attachment' in r.headers['Content-Disposition']
    assert 'poserun-share-card.svg' in r.headers['Content-Disposition']
    assert 'no-store' in r.headers['Cache-Control']
    svg = r.get_data(as_text=True)
    assert '10.00 km' in svg and '手工记录 · 未核验' in svg
    assert 'PRIVATE-NOTE' not in svg and 'share_a' not in svg


def test_ab_same_name_same_fit_same_time_isolation(app):
    app.config['SHARE_CARD_ENABLED'] = True
    client = app.test_client()
    ha, hb = _login(client, 'share_a'), _login(client, 'share_b')
    # 同名两人、同 FIT（同 sha/同时间/同距离）——内容相同但访问不得交叉
    ga, gb = _import_gpx(client, ha), _import_gpx(client, hb)
    assert ga['file_sha256'] == gb['file_sha256'] and ga['start_time'] == gb['start_time']
    assert ga['id'] != gb['id']
    # 同时间不同距离的手工活动：卡片内容必须各自独立
    ma = _manual(client, ha, 10, 50, notes='A-ONLY-SECRET')
    mb = _manual(client, hb, 21.0975, 105, notes='B-ONLY-SECRET')
    ra = client.get('/api/running/activities/%d/share-card' % ma['id'], headers=ha)
    rb = client.get('/api/running/activities/%d/share-card' % mb['id'], headers=hb)
    assert ra.status_code == rb.status_code == 200
    sa, sb = ra.get_data(as_text=True), rb.get_data(as_text=True)
    assert '10.00 km' in sa and '21.10 km' not in sa and 'B-ONLY' not in sa
    assert '21.10 km' in sb and '10.00 km' not in sb and 'A-ONLY' not in sb
    # 交叉访问：B 拿 A 的 aid → 404（owner 参数伪造无效）
    cross = client.get('/api/running/activities/%d/share-card?owner=%d&user_id=%d'
                       % (ma['id'], app.config['TEST_IDS']['share_a'], app.config['TEST_IDS']['share_a']),
                       headers=hb)
    assert cross.status_code == 404
    cross2 = client.get('/api/running/activities/%d/share-card' % ga['id'], headers=hb)
    assert cross2.status_code == 404
    # 各自同 FIT 卡片可下载且不含对方账号名/坐标/文件名
    for headers, aid in ((ha, ga['id']), (hb, gb['id'])):
        r = client.get('/api/running/activities/%d/share-card' % aid, headers=headers)
        assert r.status_code == 200
        svg = r.get_data(as_text=True)
        for leak in ('share_a', 'share_b', '31.2304', '121.4737', 'secret-device-name',
                     ga['file_sha256']):
            assert leak not in svg


def test_soft_deleted_404(app):
    app.config['SHARE_CARD_ENABLED'] = True
    client = app.test_client()
    ha = _login(client, 'share_a')
    a = _manual(client, ha, 10, 50)
    assert client.delete('/api/running/activities/%d' % a['id'], headers=ha).status_code == 200
    assert client.get('/api/running/activities/%d/share-card' % a['id'], headers=ha).status_code == 404


def test_invalid_timezone_400(app):
    app.config['SHARE_CARD_ENABLED'] = True
    client = app.test_client()
    ha = _login(client, 'share_a')
    a = _manual(client, ha, 10, 50)
    r = client.get('/api/running/activities/%d/share-card?timezone=Not/AZone' % a['id'], headers=ha)
    assert r.status_code == 400
    r = client.get('/api/running/activities/%d/share-card?timezone=America/New_York' % a['id'], headers=ha)
    assert r.status_code == 200 and '2026-11-23（America/New_York）' in r.get_data(as_text=True)


def test_demo_activity_rejected(app):
    app.config['SHARE_CARD_ENABLED'] = True
    client = app.test_client()
    ha = _login(client, 'share_a')
    store = app.extensions['running_store']
    row, created = store.add(app.config['TEST_IDS']['share_a'], {
        'start_time': '2026-11-23T23:30:00Z', 'sport': 'running', 'distance_m': 5000,
        'duration_s': 1500, 'source': 'demo'})
    assert created
    r = client.get('/api/running/activities/%d/share-card' % row['id'], headers=ha)
    assert r.status_code == 400
    assert '演示' in r.get_json()['error']


@pytest.mark.parametrize('source', ['api', 'garmin_api', 'garmin', 'future-source'])
def test_unlicensed_source_cannot_create_share_copy(app, source):
    client = app.test_client()
    owner, other = _login(client, 'share_a'), _login(client, 'share_b')
    row, _ = app.extensions['running_store'].add(app.config['TEST_IDS']['share_a'], {
        'source': source, 'start_time': '2026-11-23T23:30:00Z', 'sport': 'running',
        'distance_m': 5000, 'duration_s': 1500})
    # A caller cannot relabel a stored Personal API row as a local FIT upload.
    path = '/api/running/activities/%d/share-card?source=fit' % row['id']
    assert client.get(path, headers=owner).status_code == 404
    app.config['SHARE_CARD_ENABLED'] = True
    denied = client.get(path, headers=owner)
    assert denied.status_code == 403
    assert denied.get_json() == {'error': '此来源未获转分享授权，不能生成分享卡。'}
    assert denied.cache_control.no_store and 'Content-Disposition' not in denied.headers
    assert client.get(path, headers=other).status_code == 404


def test_detail_exposes_owner_source_eligibility_only_when_enabled(app):
    client = app.test_client()
    owner, other = _login(client, 'share_a'), _login(client, 'share_b')
    for source in ('fit', 'manual', 'gpx', 'tcx', 'demo', 'api', 'garmin', 'garmin_api', 'unknown'):
        row, _ = app.extensions['running_store'].add(app.config['TEST_IDS']['share_a'], {
            'source': source, 'start_time': '2026-11-23T23:30:00Z', 'sport': 'running'})
        path = '/api/running/activities/%d' % row['id']
        app.config['SHARE_CARD_ENABLED'] = False
        assert 'share_card_source_allowed' not in client.get(path, headers=owner).json['activity']
        app.config['SHARE_CARD_ENABLED'] = True
        assert client.get(path, headers=other).status_code == 404
        assert client.get(path, headers=owner).json['activity']['share_card_source_allowed'] is (
            source in ('fit', 'manual', 'gpx', 'tcx'))


def test_no_schema_change_and_stateless_generation(app, tmp_path):
    app.config['SHARE_CARD_ENABLED'] = True
    client = app.test_client()
    ha = _login(client, 'share_a')
    a = _manual(client, ha, 10, 50)
    db = tmp_path / 'running.db'
    conn = sqlite3.connect(str(db))
    version = conn.execute('PRAGMA user_version').fetchone()[0]
    tables = sorted(r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"))
    conn.close()
    assert version == SCHEMA_VERSION
    assert not any('share' in t for t in tables)
    before = db.read_bytes()
    for _ in range(3):
        assert client.get('/api/running/activities/%d/share-card' % a['id'], headers=ha).status_code == 200
    assert db.read_bytes() == before, '分享卡生成必须零写库（无状态）'
    conn = sqlite3.connect(str(db))
    assert sorted(r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")) == tables
    assert conn.execute('PRAGMA user_version').fetchone()[0] == version
    conn.close()