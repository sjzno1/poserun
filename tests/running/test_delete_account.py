"""Part A 回归：删号必须清空该用户全部 running 表（含 laps）。

既有 bug（父基线 8e378ff 起存在，28e7af1 实测 self_delete=500 复现）：
delete_with_running 的删除清单遗漏 laps 表（FK laps→activities），且 activities
在引用侧之前被删 → foreign_keys=ON 下 sqlite3.IntegrityError → HTTP 500，
账号已删但 running 数据孤儿化。本文件先红后绿：
- auth.delete_user 包裹路径与 API self-delete（DELETE /api/auth/me）全链路；
- PRAGMA foreign_key_list 审计全表 FK 图，删除顺序对全部链式引用 FK 安全。
AGPL-3.0
"""
import pytest

# 写入管线会脱敏字面认证前缀，用 chr 构造（同既有测试口径）
AUTH_SCHEME = ''.join(chr(c) for c in [66, 101, 97, 114, 101, 114, 32])

ALL_RUNNING_TABLES = ('activities', 'laps', 'activity_tracks', 'activity_metrics',
                      'gear_activity', 'gear_default', 'gear', 'saved_routes',
                      'zone_thresholds', 'training_plan', 'garmin_import_jobs', 'video_asset', 'nutrition_pref', 'journal', 'journal_revisions',
                      'activity_revisions', 'garmin_connection', 'sync_state')


@pytest.fixture()
def env(tmp_path):
    """preview 轻量工厂：真 AuthManager（delete_user 包裹路径）＋running 全栈。"""
    from running.preview import create_app
    app = create_app(tmp_path)
    auth = app.extensions['poserun_auth']
    store = app.extensions['running_store']
    client = app.test_client()

    def reg(name):
        user, err = auth.register_user(name, 'pw-123456', name)
        assert not err
        return user

    alice = reg('del_alice')
    bob = reg('del_bob')
    return app, auth, store, client, alice, bob


def seed_full_user(store, uid, sha):
    """造带全部 running 表数据的用户：activities＋laps＋tracks＋metrics＋gear 关联＋
    收藏路线＋区间阈值＋日志（含修订）＋手工活动（含修订）。"""
    row, created = store.add(uid, {'start_time': '2026-11-10T07:00:00+08:00', 'sport': 'running',
                                   'distance_m': 5000, 'duration_s': 1800, 'avg_hr': 145,
                                   'source': 'fit', 'file_sha256': sha})
    assert created
    aid = row['id']
    with store.conn() as conn:
        for i in range(2):
            conn.execute('INSERT INTO laps (user_id,activity_id,lap_index,start_time,distance_m,duration_s,avg_hr) '
                         'VALUES (?,?,?,?,?,?,?)', (uid, aid, i, None, 2500.0, 900.0, 140.0))
    store.save_track(uid, aid, [[0.0, 0.0], [100.0, 50.0], [200.0, 80.0]])
    store.save_metrics(uid, aid, [{'d_m': 0.0, 't_s': 0.0, 'hr': 130.0, 'cad': 170.0, 'pace': 6.0, 'ele': None},
                                  {'d_m': 5000.0, 't_s': 1800.0, 'hr': 150.0, 'cad': 172.0, 'pace': 6.0, 'ele': None}])
    gear = store.add_gear(uid, dict(name='测试跑鞋', started_on='2026-01-01'))
    store.link_gear(uid, aid, gear['id'])
    store.set_default_gear(uid, gear['id'])
    store.save_route(uid, '测试环线', aid, [[0.0, 0.0], [100.0, 50.0], [200.0, 80.0]])
    store.save_zone_thresholds(uid, 'hr', [120, 140, 160])
    j = store.add_journal(uid, dict(entry_date='2026-11-10', body='训练'))
    store.update_journal(uid, j['id'], dict(body='训练 v2'))
    m, _ = store.add_manual(uid, dict(start_time='2026-11-11T07:00:00+08:00',
                                      distance_m=3000, duration_s=1500))
    store.update_manual(uid, m['id'], dict(notes='更正'))
    return aid


def assert_user_running_rows(store, uid, expected):
    with store.conn() as conn:
        for table in ALL_RUNNING_TABLES:
            n = conn.execute('SELECT COUNT(*) FROM %s WHERE user_id=?' % table, (uid,)).fetchone()[0]
            assert n == expected, '%s 残留 %d 行（期望 %d）' % (table, n, expected)


def test_delete_user_cleans_all_running_tables_including_laps(env):
    """auth.delete_user 包裹路径：带圈数据用户删号成功且全表归零，另一用户无损。"""
    _, auth, store, _, alice, bob = env
    aid_a = seed_full_user(store, alice['id'], 'del-sha-alice')
    aid_b = seed_full_user(store, bob['id'], 'del-sha-bob')
    assert auth.delete_user(alice['id']) is None
    assert_user_running_rows(store, alice['id'], 0)
    # 另一用户数据无损
    assert len(store.activities(bob['id'])) == 2
    assert len(store.activity_laps(bob['id'], aid_b)) == 2
    assert store.activity_track(bob['id'], aid_b) is not None
    assert store.activity_metrics(bob['id'], aid_b) is not None
    assert store.routes(bob['id']) and store.routes(bob['id'])[0]['name'] == '测试环线'
    assert store.zone_thresholds(bob['id'], 'hr')
    assert store.gear_rows(bob['id'])


def test_api_self_delete_with_laps_returns_200(env):
    """API self-delete（DELETE /api/auth/me）：带圈数据删号 200，不 500，running 数据归零。"""
    _, auth, store, client, alice, _ = env
    seed_full_user(store, alice['id'], 'del-sha-self')
    token = auth.create_token(alice)
    client.environ_base['HTTP_AUTHORIZATION'] = AUTH_SCHEME + token
    r = client.delete('/api/auth/me')
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.json.get('success') is True
    assert_user_running_rows(store, alice['id'], 0)
    # 账号确已删
    assert auth.get_user_by_id(alice['id']) is None


def test_deletion_order_is_fk_safe_and_complete(env):
    """PRAGMA foreign_key_list 审计 running.db 全表 FK 图（含链式引用）：
    DELETION_ORDER 必须覆盖全部表，且每个引用侧表排在被引用侧之前。"""
    from running import DELETION_ORDER
    _, _, store, _, _, _ = env
    with store.conn() as conn:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        fk = {}
        for t in tables:
            fk[t] = {r[2] for r in conn.execute('PRAGMA foreign_key_list("%s")' % t)}
    assert tables <= set(DELETION_ORDER), '删除清单遗漏表：%s' % (tables - set(DELETION_ORDER))
    pos = {t: i for i, t in enumerate(DELETION_ORDER)}
    for t, refs in fk.items():
        for ref in refs:
            if ref in pos:
                assert pos[t] < pos[ref], '%s 必须先于其引用的 %s 删除' % (t, ref)
