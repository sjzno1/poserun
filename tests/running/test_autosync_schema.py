"""P3 自动同步切片 schema v8→v9：additive 扩展 sync_state（设置/排程/退避/预算列）。

契约：
- v9 仅 ALTER TABLE ADD COLUMN（幂等、可重跑、不 DROP、不碰旧数据）；
- 旧行保留默认值（auto_enabled=0、interval_hours=6、budget_used=0）；
- 回滚到 v8 代码仅重置 user_version，新列留存无害。
AGPL-3.0
"""
import pytest

from running.running_store import RunningStore, SCHEMA_VERSION

NEW_COLUMNS = ('auto_enabled', 'interval_hours', 'next_run_at', 'backoff_until',
               'last_success_at', 'last_error_at', 'error_summary', 'fail_streak',
               'budget_day', 'budget_used')


@pytest.fixture()
def store(tmp_path):
    return RunningStore(tmp_path / 'running.db')


def test_schema_v9_additive_auto_sync_columns(store):
    assert SCHEMA_VERSION == 19
    with store.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        cols = {r[1] for r in conn.execute('PRAGMA table_info(sync_state)')}
    assert cols == {'user_id', 'last_run_at', 'status', 'error'} | set(NEW_COLUMNS)


def test_v8_to_v9_migration_keeps_existing_data(tmp_path):
    db = str(tmp_path / 'v8.db')
    store = RunningStore(db)
    row, created = store.add(1, {'start_time': '2026-11-10T07:00:00+08:00', 'sport': 'running',
                                 'distance_m': 5000, 'duration_s': 1800, 'source': 'fit',
                                 'file_sha256': 'autosync-legacy-sha'})
    assert created
    with store.conn() as conn:
        conn.execute("INSERT INTO sync_state (user_id,last_run_at,status,error) "
                     "VALUES (1,'2026-11-22T00:00:00+00:00','ok',NULL)")
        # 模拟 v8 库：撤掉 v9 新列并回退版本号
        for col in NEW_COLUMNS:
            conn.execute('ALTER TABLE sync_state DROP COLUMN %s' % col)
        conn.execute('PRAGMA user_version = 8')
    again = RunningStore(db)  # v9 代码重开 v8 库：additive 补列，旧数据零丢失
    with again.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        cols = {r[1] for r in conn.execute('PRAGMA table_info(sync_state)')}
        assert set(NEW_COLUMNS) <= cols
        st = conn.execute('SELECT * FROM sync_state WHERE user_id=1').fetchone()
    assert st['last_run_at'] == '2026-11-22T00:00:00+00:00' and st['status'] == 'ok'
    assert st['auto_enabled'] == 0 and st['interval_hours'] == 6
    assert st['budget_used'] == 0 and st['fail_streak'] == 0
    assert len(again.activities(1)) == 1
    # 幂等重跑：再次重开不报错、版本不变
    again2 = RunningStore(db)
    with again2.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION

def test_v13_to_v14_preserves_old_rows_and_is_idempotent(tmp_path):
    # The v13 pre-image is the populated v14 table minus its sole additive column.
    db = str(tmp_path / 'v8.db')
    store = RunningStore(db)
    (row, created) = store.add(1, {'start_time': '2026-11-10T07:00:00+08:00', 'sport': 'running', 'distance_m': 5000, 'duration_s': 1800, 'source': 'fit', 'file_sha256': 'autosync-legacy-sha'})
    assert created
    _, second_created = store.add(2, {'start_time': '2026-11-10T07:00:00+08:00', 'sport': 'running', 'distance_m': 5000, 'duration_s': 1800, 'source': 'fit', 'file_sha256': 'autosync-legacy-sha'})
    assert second_created
    with store.conn() as conn:
        conn.execute("ALTER TABLE activities DROP COLUMN subtype")
        conn.execute("PRAGMA user_version = 13")
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 13
        assert [row[0] for row in conn.execute("PRAGMA integrity_check")] == ["ok"]
        old_info = tuple(tuple(row) for row in conn.execute("PRAGMA table_info(activities)"))
        assert 'subtype' not in {row[1] for row in old_info}
        before = tuple(tuple(row) for row in conn.execute("SELECT * FROM activities ORDER BY rowid"))
        assert len(before) == 2
    for _ in range(2):
        store = RunningStore(db)
        with store.conn() as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
            assert [row[0] for row in conn.execute("PRAGMA integrity_check")] == ["ok"]
            assert list(conn.execute("PRAGMA foreign_key_check")) == []
            migrated_info = tuple(tuple(row) for row in conn.execute("PRAGMA table_info(activities)"))
            # v13 预影像＝当前 schema 减掉 subtype（field_stamps_json 仍在），故迁移只把 subtype
            # 追加回末尾：老列顺序与 cid 逐字节不变、新列 NULL（additive 铁证）。
            assert migrated_info[:-1] == old_info
            assert migrated_info[-1][1] == 'subtype'
            after = tuple(tuple(row) for row in conn.execute("SELECT * FROM activities ORDER BY rowid"))
            assert tuple(row[:-1] for row in after) == before
            assert all(row[-1] is None for row in after)
