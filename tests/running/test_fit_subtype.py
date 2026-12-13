import io
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

from running.fit_import import parse_fit
from running.running_store import RunningStore
from running.running_store import SCHEMA_VERSION
from test_activities import web  # shared isolated API fixture


@pytest.mark.parametrize(('sport', 'sub_sport', 'expected'), [
    (1, 1, 'treadmill'), (1, 2, 'street'), (1, 3, 'trail'),
    (1, 4, 'track'), (1, 45, 'indoor_running'), (1, 0, None),
    (1, 7, None), (1, 250, None), (1, 255, None), (1, None, None),
    (2, 3, None), (4, 1, None), (0, 4, None), (None, 4, None),
    (250, 4, None), (255, 4, None),
])
def test_fit_session_mapping(synthetic_fit, sport, sub_sport, expected):
    assert parse_fit(synthetic_fit(sub_sport, sport))['subtype'] == expected


def test_subtype_api_dedup_and_owner_scope(web, synthetic_fit):
    client, uid, app = web
    url = '/api/running/activities'

    def upload(raw):
        return client.post(url + '/import', data={'file': (io.BytesIO(raw), 'synthetic.fit')})

    trail = synthetic_fit(3)
    r = upload(trail)
    assert r.status_code == 201
    aid = r.json['activity']['id']
    assert r.json['activity']['subtype'] == 'trail'
    detail = url + '/' + str(aid)
    assert client.get(detail).json['activity']['subtype'] == 'trail'
    assert client.get(url).json['activities'][0]['subtype'] == 'trail'
    for raw in (trail, synthetic_fit(4)):
        r = upload(raw)
        assert r.status_code == 200 and r.json['duplicate']
        assert (r.json['activity']['id'], r.json['activity']['subtype']) == (aid, 'trail')
    assert len(client.get(url).json['activities']) == 1

    app.config['MANUAL_ENTRY_ENABLED'] = True
    r = client.post(url, json={'start_time': '2026-11-18T08:00:00Z', 'subtype': 'track'})
    assert r.status_code == 201 and r.json['activity']['subtype'] is None
    assert client.patch(detail, json={'notes': 'synthetic edit', 'subtype': 'track'}).status_code == 403

    uid[0] = 2
    assert client.get(detail).status_code == 404
    assert client.get(url).json['activities'] == []
    r = upload(trail)
    assert r.status_code == 201 and not r.json['duplicate']
    assert r.json['activity']['id'] != aid
    assert r.json['activity']['subtype'] == 'trail'


def test_v13_upgrade_backup_and_process_restart(tmp_path, synthetic_fit):
    db = tmp_path / 'running.db'
    RunningStore(db)
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript('ALTER TABLE activities DROP COLUMN subtype; PRAGMA user_version=13;')
        conn.execute('''INSERT INTO activities
            (id,user_id,start_time,sport,distance_m,duration_s,source,imported_at,notes)
            VALUES (1,7,'2026-11-18T08:00:00+00:00','running',5000,1800,'fit','synthetic','legacy')''')
        conn.commit()
        legacy = conn.execute('SELECT * FROM activities').fetchone()

    store = RunningStore(db)
    with store.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        assert tuple(conn.execute('SELECT * FROM activities').fetchone()) == legacy + (None,)
        assert conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
    backup = db.with_name('running.db.bak-v13')
    with closing(sqlite3.connect(f'{backup.as_uri()}?mode=ro', uri=True)) as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 13
        assert conn.execute('SELECT * FROM activities').fetchone() == legacy
    old_duplicate, created = store.add(7, dict(parse_fit(synthetic_fit(3)), start_time=legacy[2]))
    assert not created and old_duplicate['id'] == 1 and old_duplicate['subtype'] is None
    added, created = store.add(7, parse_fit(synthetic_fit(3)))
    assert created
    subprocess.run([sys.executable, '-c', '''
import sys
from running.running_store import RunningStore, SCHEMA_VERSION
s = RunningStore(sys.argv[1])
assert sorted((row['id'], row['subtype']) for row in s.activities(7)) == [(1, None), (int(sys.argv[2]), 'trail')]
assert s.activities(8) == []
with s.conn() as c:
    assert c.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
    assert c.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert c.execute('PRAGMA foreign_key_check').fetchall() == []
''', str(db), str(added['id'])], check=True)
    assert sorted(p.name for p in tmp_path.glob('*.bak-*')) == ['running.db.bak-v13']
