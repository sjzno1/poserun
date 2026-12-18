"""Private, per-user SQLite activities. AGPL-3.0.
P2 第三切片 schema v4：activities 增 elevation_gain_m；新增 laps 圈表（复合 owner 键）。
P2 第五切片 schema v5：additive 新增 activity_tracks 抽稀轨迹表（CREATE TABLE IF NOT EXISTS；
回滚到 v4 代码仅重置 user_version，空表留存无害，不 DROP 任何数据）。
P2 缺口批切片② schema v6：additive 新增 saved_routes 收藏路线快照表（命名轨迹快照，
源活动软删后快照仍保留；回滚到 v5 代码仅重置 user_version，空表留存无害，不 DROP 任何数据）。
P2 缺口批切片③ schema v7：additive 新增 activity_metrics 分面图指标序列表（等距采样 hr/cad/pace/ele，
仅本人、软删不返回；回滚到 v6 代码仅重置 user_version，空表留存无害，不 DROP 任何数据）。
P2 缺口批切片⑥ schema v8：additive 新增 zone_thresholds 本人版本化区间阈值表（hr/pace，
每次保存新增版本、旧版保留可追溯；回滚到 v7 代码仅重置 user_version，空表留存无害，不 DROP 任何数据）。
P3 自动同步切片 schema v9：additive 扩展 sync_state 列（auto_enabled/interval_hours/next_run_at/
backoff_until/last_success_at/last_error_at/error_summary/fail_streak/budget_day/budget_used），
承载每连接自动同步设置、排程、指数退避与佳明日预算计数（100 次/天/连接，每次 HTTP 尝试计 1）；
回滚到 v8 代码仅重置 user_version，新列留存无害，不 DROP 任何数据。
P3 缺口批切片⑨ schema v10：additive 新增 training_plan 可调整训练计划草案表（owner 隔离＋
软删＋版本化：每次保存新增版本、旧版保留可追溯，确认置 confirmed，撤销软删当前版本回退上一版）；
回滚到 v9 代码仅重置 user_version，新表留存无害，不 DROP 任何数据。
P3 缺口批切片⑩ schema v11：additive 新增 garmin_import_jobs 佳明导出 ZIP 后台导入任务表
（服务端随机 id、owner 隔离、pending/running/done/failed 状态、total/processed/四类计数、
error 脱敏、failures_json 失败明细上限 50 条）；回滚到 v10 代码仅重置 user_version，
新表留存无害，不 DROP 任何数据。
P3 缺口批切片⑧ schema v12：additive 新增 video_asset 入门动作视频库授权元数据表
（服务端随机 id、owner 隔离、授权字段 source/author/consent_ref/license_expiry、
hidden 软下架、到期自动下架；只存元数据不存视频字节，媒体就地流式读取零拷贝）；
回滚到 v11 代码仅重置 user_version，新表留存无害，不 DROP 任何数据。
P3 缺口批切片⑨ schema v13：additive 新增 nutrition_pref 补给/饮水卡本人偏好表
（user_id 主键单行、allergens_exclude JSON 列表、diet_pattern、climate_hint、updated_at；
读不建行、upsert 覆盖）；回滚到 v12 代码仅重置 user_version，新表留存无害，不 DROP 任何数据。
C.1 字段级并发合并切片 schema v16：additive 给 journal 增列 field_stamps_json（每字段最近
更新时间戳，供 409 冲突响应回传「各字段更新时间戳」）；老行该列为 NULL，服务端按行级
updated_at/created_at 等价推导（stamp_source='row'），绝不 DROP/改写既有行；journal.revision
（每行服务器版本号）自 v3 起已存在且 NOT NULL DEFAULT 0，老行天然为 0，本切片只做增量比较，
不改其语义；journal_revisions 快照表结构不动，其 prior_json 已含 revision，可继续用于字段级对账。
回滚到 v15 代码仅重置 user_version，新列留存无害（旧代码用 SELECT * 读到多出的列会被
_journal_row_public 之外路径忽略——journal 读路径已显式剥离该列），不 DROP 任何数据。
C.2 字段级并发合并扩展至装备 schema v17：additive 给 gear 增列 revision（行级乐观锁基线，
journal.revision 自 v3 即有、gear 从未有，本片照同一声明 NOT NULL DEFAULT 0 补列）与
field_stamps_json（每字段最近更新时间戳，语义与 journal 完全同构、共用同一批 helper）；
迁移只 ALTER ADD COLUMN、老库缺 gear 表跳过（v1/v2 时代 gear 尚未建，由 BASE_SCHEMA 建全列），
既有行 revision 天然回填为 0、新列保持 NULL，绝不 DROP/改写既有行。GEAR_FIELD_MERGE_ENABLED
默认关＝gear 全部读路径逐字节零变化：两新列在对外投影里剥离（field_stamps_json 恒剥离、
revision 仅旗标开时暴露），关态永不写入新列。回滚到 v16 代码仅重置 user_version，
新列留存无害（旧代码的 gear 读路径全经 _gear_with_stats 出口统一剥离），不 DROP 任何数据。
C.3 字段级并发合并收尾至活动表 schema v18：**复用** activities 自 v2 起就存在的 revision
列（乐观锁基线，update_manual 早已 revision+1）与既有 activity_revisions 版本链（更正历史
快照，建表于本文件 BASE_SCHEMA、写入在 update_manual、读取在 revisions()），**不建第二套
乐观锁、不加第二张版本表**；仅 additive 补 activities.field_stamps_json TEXT（逐字段
更新时间戳，语义与 journal v16 / gear v17 完全同构、共用同一批 helper）。老行该列保持
NULL，读时按行级 imported_at 等价推导并标 stamp_source='row'（activities 既无 updated_at
也无 created_at，imported_at 就是该行的建行时刻）。ACTIVITY_FIELD_MERGE_ENABLED 默认关＝
活动全部读/写路径逐字节零变化：该列恒不写入、恒在对外投影里剥离（activities 的 revision 列
本就对客户端可见，故本切片开态也不新增任何响应键），关态不比 revision、不 409。
回滚到 v17 代码仅重置 user_version，新列留存无害（活动读路径全经 public_activity 出口剥离），
不 DROP 任何数据。
r42c 建议采纳切片 schema v19：additive 新增 advice_ack 训练建议采纳/忽略状态表
（user_id+advice_id 复合主键、state∈{adopted,dismissed}、updated_at；upsert 覆盖、
cleared＝删除该行；advice_id 为建议即时计算载荷的确定性 sha 前缀，见 training_advice.
advice_id）。schema 升级无条件（与旗标解耦），功能读写路径全部经 TRAINING_ADVICE_ACK_ENABLED
门控（默认关＝零行为变化，空表留存无害）。回滚到 v18 代码仅重置 user_version，
新表留存无害，不 DROP 任何数据。"""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from measurement_safety import finite, rounded
from .key_vault import KeyVault, ENC_PREFIX

MAX_NOTES = 2000
MAX_GEAR_NAME = 120
MAX_JOURNAL_BODY = 20000
MAX_ROUTE_NAME = 80
SCHEMA_VERSION = 20

# 字段级加密旗标：默认关（关闭时对现有行为逐字节不变，不加解密、不改写库）。
# 开启后 journal.private_notes 写入加密、读时解密；密文自识别（enc:v1: 前缀），双读兼容历史明文。
# 密钥体系复用 running/key_vault.py 的 Fernet 信封（env GARMIN_KEY_SECRET → OS keyring → 0600 文件回退）。
# 安全契约：解密失败 fail-closed（明确错误语义），绝不返回密文或伪造明文；
# 列表/聚合/分享/导出投影的 SQL 层 private_notes 隔离契约保持不变。
# 快照契约：旗标开启后 journal_revisions.prior_json 内的 private_notes 同样加密，
# 读取时解密回明文；不把「快照残留明文」当作可接受状态。
FIELD_ENCRYPTION_ENABLED = False
# 主密钥是否走 OS 钥匙环：与佳明连接密钥库同一语义（默认 True，容器内无钥匙环服务时
# 自动回退到数据目录下的 0600 文件）。测试置 False 以免写入真实钥匙环。
FIELD_ENCRYPTION_USE_KEYRING = True
# 字段加密主密钥目录（相对数据库所在目录）：必须是持久卷，见 RunningStore._vault 注释。
FIELD_VAULT_SUBDIR = 'field-vault'

# 字段级并发合并旗标（C.1 最小垂直切片）：默认关。
# 关时的硬契约＝旧行为逐字节零变化：请求体里的 base_revision 一律忽略（不比较、不 409）、
# journal.field_stamps_json 永不写入（保持 NULL）、响应体键集与旧版完全一致；
# 带 base_revision 的旧客户端也不会因为本旗标关而拿到新键。
# 开时的增量为：带 base_revision 的更新/删除在同事务内比对行级 revision，不一致 → 409 +
# 当前行全字段值 + 各字段更新时间戳；每次成功写入顺带记录各字段时间戳。
# revision 列与 field_stamps_json 列的 schema 迁移/回填不受本旗标控制（纯加列无害）。
JOURNAL_FIELD_MERGE_ENABLED = False
# C.2 同模式扩展至装备（gear 表）旗标：默认关。关时硬契约与 journal 完全同款——
# base_revision 一律忽略（不比较、不 409）、gear.field_stamps_json/revision 对外不暴露且
# 关态零写入、响应键集与旧版逐字节一致；开时带 base_revision 的更新/退役在同事务内比对
# gear.revision，不等 → 409＋当前行全字段值＋各字段更新时间戳＋墓碑（retired_on/deleted_at）。
GEAR_FIELD_MERGE_ENABLED = False
# C.3 同模式收尾至活动表（activities）旗标：默认关（独立灰度，与 journal/gear 互不牵连）。
# 关时硬契约与两片同款——base_revision 一律忽略（不比较、不 409）、activities.field_stamps_json
# 零写入且恒在对外投影里剥离、响应键集与旧版逐字节一致；开时带 base_revision 的更正/删除在
# 同事务内比对 activities.revision（该列自 schema v2 即有，本片只比较不改语义），不等 →
# 409＋服务器现值全字段＋逐字段时间戳＋deleted_at 墓碑。版本历史仍由既有 activity_revisions
# 承载（本切片不新增版本表，也不改 prior_json 结构）。
ACTIVITY_FIELD_MERGE_ENABLED = False
# journal 中用户可编辑、参与字段级合并的字段（单文档语义；entry_date 受每日一条唯一索引约束）。
JOURNAL_EDITABLE_FIELDS = ('entry_date', 'body', 'private_notes')
# gear 中用户可编辑、参与字段级合并的字段（retired_on 只经退役流程写入，作为墓碑字段呈现）。
GEAR_EDITABLE_FIELDS = ('name', 'brand_model', 'started_on', 'notes', 'max_distance_km')
# activities 中可更正、参与字段级合并的字段（＝update_manual 的字段集合；设备来源记录仍只读，
# 见 DeviceSourceError。elevation_gain_m/subtype/device 等列不在手工更正路径里，故不参与合并，
# 免得把「不可更正的列」当成可冲突字段回给客户端）。
ACTIVITY_EDITABLE_FIELDS = ('start_time', 'distance_m', 'duration_s', 'avg_hr', 'notes')

BASE_SCHEMA = """
    CREATE TABLE IF NOT EXISTS activities (
      id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
      start_time TEXT NOT NULL, sport TEXT NOT NULL,
      distance_m REAL, duration_s REAL, avg_hr REAL, elevation_gain_m REAL,
      source TEXT NOT NULL, device TEXT, file_sha256 TEXT, garmin_activity_id TEXT,
      imported_at TEXT NOT NULL,
      notes TEXT, deleted_at TEXT, revision INTEGER NOT NULL DEFAULT 0,
      subtype TEXT,
      field_stamps_json TEXT,
      UNIQUE(user_id,file_sha256), UNIQUE(user_id,garmin_activity_id));
    CREATE INDEX IF NOT EXISTS activity_user_time ON activities(user_id,start_time);
    CREATE TABLE IF NOT EXISTS garmin_connection (
      user_id INTEGER PRIMARY KEY, key_encrypted TEXT NOT NULL,
      key_expiry TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS garmin_sync_runs (
      id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES garmin_connection(user_id) ON DELETE CASCADE,
      trigger_kind TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT NOT NULL,
      received INTEGER NOT NULL, imported INTEGER NOT NULL, duplicate INTEGER NOT NULL,
      skipped INTEGER NOT NULL, failed INTEGER NOT NULL, status TEXT NOT NULL, error_category TEXT,
      CHECK(received = imported + duplicate + skipped + failed));
    CREATE INDEX IF NOT EXISTS garmin_sync_runs_owner ON garmin_sync_runs(user_id,id);
    CREATE INDEX IF NOT EXISTS garmin_sync_runs_status ON garmin_sync_runs(user_id,status,id);
    CREATE TABLE IF NOT EXISTS sync_state (
      user_id INTEGER PRIMARY KEY, last_run_at TEXT, status TEXT, error TEXT,
      auto_enabled INTEGER NOT NULL DEFAULT 0,
      interval_hours INTEGER NOT NULL DEFAULT 6,
      next_run_at TEXT, backoff_until TEXT,
      last_success_at TEXT, last_error_at TEXT, error_summary TEXT,
      fail_streak INTEGER NOT NULL DEFAULT 0,
      budget_day TEXT, budget_used INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS activity_revisions (
      id INTEGER PRIMARY KEY, activity_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
      changed_at TEXT NOT NULL, prior_json TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS revision_activity ON activity_revisions(activity_id,id);
    CREATE UNIQUE INDEX IF NOT EXISTS activity_owner_id ON activities(user_id,id);
    CREATE TABLE IF NOT EXISTS gear (
      id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
      name TEXT NOT NULL, brand_model TEXT, started_on TEXT, retired_on TEXT,
      notes TEXT, max_distance_km REAL,
      created_at TEXT NOT NULL, deleted_at TEXT,
      revision INTEGER NOT NULL DEFAULT 0, field_stamps_json TEXT,
      UNIQUE(user_id,id));
    CREATE TABLE IF NOT EXISTS gear_activity (
      user_id INTEGER NOT NULL, activity_id INTEGER NOT NULL, gear_id INTEGER NOT NULL,
      linked_at TEXT NOT NULL,
      PRIMARY KEY(user_id,activity_id),
      FOREIGN KEY(user_id,activity_id) REFERENCES activities(user_id,id),
      FOREIGN KEY(user_id,gear_id) REFERENCES gear(user_id,id));
    CREATE INDEX IF NOT EXISTS gear_activity_gear ON gear_activity(user_id,gear_id);
    CREATE TABLE IF NOT EXISTS gear_default (
      user_id INTEGER PRIMARY KEY, gear_id INTEGER NOT NULL,
      FOREIGN KEY(user_id,gear_id) REFERENCES gear(user_id,id));
    CREATE TABLE IF NOT EXISTS journal (
      id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
      entry_date TEXT NOT NULL, body TEXT NOT NULL, private_notes TEXT,
      created_at TEXT NOT NULL, updated_at TEXT,
      revision INTEGER NOT NULL DEFAULT 0, deleted_at TEXT,
      field_stamps_json TEXT,
      UNIQUE(user_id,id));
    CREATE UNIQUE INDEX IF NOT EXISTS journal_owner_date ON journal(user_id,entry_date) WHERE deleted_at IS NULL;
    CREATE TABLE IF NOT EXISTS journal_revisions (
      id INTEGER PRIMARY KEY, journal_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
      changed_at TEXT NOT NULL, prior_json TEXT NOT NULL,
      FOREIGN KEY(user_id,journal_id) REFERENCES journal(user_id,id));
    CREATE INDEX IF NOT EXISTS journal_revision_entry ON journal_revisions(journal_id,id);
    CREATE TABLE IF NOT EXISTS laps (
      user_id INTEGER NOT NULL, activity_id INTEGER NOT NULL, lap_index INTEGER NOT NULL,
      start_time TEXT, distance_m REAL, duration_s REAL, avg_hr REAL,
      PRIMARY KEY(user_id,activity_id,lap_index),
      FOREIGN KEY(user_id,activity_id) REFERENCES activities(user_id,id));
    CREATE TABLE IF NOT EXISTS activity_tracks (
      user_id INTEGER NOT NULL, activity_id INTEGER NOT NULL,
      points_json TEXT NOT NULL, point_count INTEGER NOT NULL,
      created_at TEXT NOT NULL,
      PRIMARY KEY(user_id,activity_id),
      FOREIGN KEY(user_id,activity_id) REFERENCES activities(user_id,id));
    CREATE TABLE IF NOT EXISTS saved_routes (
      id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
      name TEXT NOT NULL, source_activity_id INTEGER,
      points_json TEXT NOT NULL, point_count INTEGER NOT NULL,
      distance_m REAL, elevation_gain_m REAL,
      created_at TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS saved_route_user ON saved_routes(user_id,id);
    CREATE TABLE IF NOT EXISTS activity_metrics (
      user_id INTEGER NOT NULL, activity_id INTEGER NOT NULL,
      samples_json TEXT NOT NULL, sample_count INTEGER NOT NULL,
      axis TEXT NOT NULL DEFAULT 'distance', created_at TEXT NOT NULL,
      PRIMARY KEY(user_id,activity_id),
      FOREIGN KEY(user_id,activity_id) REFERENCES activities(user_id,id));
    CREATE TABLE IF NOT EXISTS zone_thresholds (
      user_id INTEGER NOT NULL, kind TEXT NOT NULL,
      version INTEGER NOT NULL, effective_from TEXT NOT NULL,
      boundaries_json TEXT NOT NULL, created_at TEXT NOT NULL,
      PRIMARY KEY(user_id,kind,version));
    CREATE TABLE IF NOT EXISTS training_plan (
      id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
      version INTEGER NOT NULL, plan_json TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'draft',
      diff_json TEXT, created_at TEXT NOT NULL,
      confirmed_at TEXT, deleted_at TEXT,
      UNIQUE(user_id,version));
    CREATE INDEX IF NOT EXISTS training_plan_user ON training_plan(user_id,version);
    CREATE TABLE IF NOT EXISTS garmin_import_jobs (
      id TEXT PRIMARY KEY, user_id INTEGER NOT NULL,
      status TEXT NOT NULL DEFAULT 'pending',
      total INTEGER NOT NULL DEFAULT 0,
      processed INTEGER NOT NULL DEFAULT 0,
      imported INTEGER NOT NULL DEFAULT 0,
      duplicate INTEGER NOT NULL DEFAULT 0,
      skipped INTEGER NOT NULL DEFAULT 0,
      failed INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL, finished_at TEXT,
      error TEXT, failures_json TEXT);
    CREATE INDEX IF NOT EXISTS garmin_import_jobs_user ON garmin_import_jobs(user_id,id);
    CREATE TABLE IF NOT EXISTS video_asset (
      id TEXT PRIMARY KEY, user_id INTEGER NOT NULL,
      category TEXT NOT NULL, title TEXT NOT NULL, rel_path TEXT NOT NULL,
      format TEXT, angle TEXT, text_alt TEXT,
      source TEXT, author TEXT, consent_ref TEXT, license_expiry TEXT,
      hidden INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
      UNIQUE(user_id,id));
    CREATE INDEX IF NOT EXISTS video_asset_user ON video_asset(user_id,id);
    CREATE TABLE IF NOT EXISTS nutrition_pref (
      user_id INTEGER PRIMARY KEY,
      allergens_exclude TEXT NOT NULL DEFAULT '[]',
      diet_pattern TEXT NOT NULL DEFAULT 'omnivore',
      climate_hint TEXT NOT NULL DEFAULT 'temperate',
      updated_at TEXT);
    CREATE TABLE IF NOT EXISTS health_shards (
      user_id INTEGER NOT NULL, garmin_date TEXT NOT NULL, metric TEXT NOT NULL,
      value_json TEXT NOT NULL, imported_at TEXT NOT NULL,
      UNIQUE(user_id, garmin_date, metric));
    CREATE INDEX IF NOT EXISTS health_shards_user_date ON health_shards(user_id, garmin_date);
    CREATE TABLE IF NOT EXISTS advice_ack (
      user_id INTEGER NOT NULL, advice_id TEXT NOT NULL,
      state TEXT NOT NULL CHECK(state IN ('adopted','dismissed')),
      updated_at TEXT NOT NULL, PRIMARY KEY(user_id, advice_id));
"""


class DeviceSourceError(PermissionError):
    """设备来源（fit/api）记录只读，仅手工记录可更正。"""


class JournalDateConflict(ValueError):
    """同一天已有未删除日志（每日一条，软删后可重建）。"""


class RevisionConflict(Exception):
    """乐观锁冲突（C.1 journal / C.2 gear / C.3 activities 共用）：客户端 base_revision 落后于
    服务器当前 revision（仅对应旗标开时可能抛出）。

    payload 就是 409 响应体需要的全部内容（服务端在同一事务内读出，保证与拒绝写入一致）：
      revision         服务器当前行版本
      fields           服务器当前全字段值（表各自的 EDITABLE_FIELDS；journal 的 private_notes
                       已解密——409 只在 owner 自己的写路径上出现；gear 额外呈现 retired_on 墓碑字段）
      field_updated_at 各字段最近更新时间戳（历史行无字段级记录时按行级 updated_at/created_at/
                       imported_at 推导）
      stamp_source     'field'＝字段级真实时间戳；'row'＝行级近似值（不谎称精确）
      deleted_at       删除/退役墓碑（字段级合并时「删除保持删除」的依据）
    """

    def __init__(self, payload, message='该记录已被其他端更新，需要字段级合并'):
        super().__init__(message)
        self.message = message
        self.payload = payload


class JournalRevisionConflict(RevisionConflict):
    """journal 乐观锁冲突（C.1 原异常，语义与文案不变；payload 契约见 RevisionConflict）。"""

    def __init__(self, payload, message='该日志已被其他端更新，需要字段级合并'):
        super().__init__(payload, message)


def _normalize_start(value):
    if not str(value or '').strip():
        raise ValueError('开始时间必填')
    start = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if start.tzinfo is None:
        raise ValueError('活动时间必须含时区')
    return start.astimezone(timezone.utc).isoformat()


def _check_notes(value):
    if value is not None and (not isinstance(value, str) or len(value) > MAX_NOTES):
        raise ValueError('备注不能超过 %d 字' % MAX_NOTES)


def _field_changed(new, old):
    """逐字段时间戳的「值真的变了」判定（C.3 activities 专用口径，见下）。
    activities 的 API 单位是 km/分钟、存储单位是 m/秒（routes._manual_payload 乘 1000/60），
    同值往返换算带浮点噪声（12345 → 12.345 → 12345.000000000002）：严格 != 会把「用户没碰过的
    字段」标成刚改过，字段级合并就会把该字段错误地判给本端并顶掉别处的较新编辑。故数值列按
    相对＋绝对容差（1e-6，远小于任何有意义的距离/时长精度）判等；含 None 或跨类型仍判为已变。
    journal/gear 未改用本判定：它们的可合并字段没有单位换算（字符串/日期/原样浮点）。"""
    if isinstance(new, bool) or isinstance(old, bool) or new is None or old is None:
        return new != old
    if isinstance(new, (int, float)) and isinstance(old, (int, float)):
        return abs(new - old) > 1e-6 * max(1.0, abs(old))
    return new != old


def public_activity(row):
    """activities 对外行投影（C.3）：内部实现列 field_stamps_json 恒剥离——逐字段时间戳只在
    409 冲突体里回传，列表/详情/看板/新建回执等常规读路径的响应键集与旧版逐字节一致。
    revision 列自 schema v2 起本就对外可见（手工补录页用它显示「已更正 N 次」），故不剥离，
    本切片开/关两态的键集都不变。所有 SELECT * FROM activities 的出口都必须经此函数。"""
    data = dict(row)
    data.pop('field_stamps_json', None)
    return data


class RunningStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._field_vault = None  # 惰性：密钥库目录需解析持久卷，构造期不触碰钥匙环/磁盘
        with self.conn() as conn:
            version = conn.execute('PRAGMA user_version').fetchone()[0]
            if version < 1:
                conn.executescript(BASE_SCHEMA)
            elif version < SCHEMA_VERSION:
                # 迁移前自动备份（一致性快照，确定性文件名，重跑不重复备份）。
                self._backup_before_migration(conn, version)
                if version < 2:
                    # 增量、幂等：旧库仅补列与新表，绝不 DROP/重建，已有数据不动。
                    for column, declaration in (('notes', 'TEXT'), ('deleted_at', 'TEXT'), ('revision', 'INTEGER NOT NULL DEFAULT 0')):
                        if column not in {row[1] for row in conn.execute('PRAGMA table_info(activities)')}:
                            conn.execute('ALTER TABLE activities ADD COLUMN ' + column + ' ' + declaration)
                if version < 4:
                    if 'elevation_gain_m' not in {row[1] for row in conn.execute('PRAGMA table_info(activities)')}:
                        conn.execute('ALTER TABLE activities ADD COLUMN elevation_gain_m REAL')
                if version < 8:
                    # 切片⑥：additive 补 device 溯源列（来源/设备切换断趋势）；旧行 device=NULL（诚实 unknown）。
                    if 'device' not in {row[1] for row in conn.execute('PRAGMA table_info(activities)')}:
                        conn.execute('ALTER TABLE activities ADD COLUMN device TEXT')
                if version < 9:
                    # 自动同步切片：additive 补 sync_state 自动同步设置/排程/退避/预算列；
                    # 旧行保留默认值（auto_enabled=0、interval_hours=6），已有数据不动。
                    for column, declaration in (('auto_enabled', 'INTEGER NOT NULL DEFAULT 0'),
                                                ('interval_hours', 'INTEGER NOT NULL DEFAULT 6'),
                                                ('next_run_at', 'TEXT'), ('backoff_until', 'TEXT'),
                                                ('last_success_at', 'TEXT'), ('last_error_at', 'TEXT'),
                                                ('error_summary', 'TEXT'),
                                                ('fail_streak', 'INTEGER NOT NULL DEFAULT 0'),
                                                ('budget_day', 'TEXT'),
                                                ('budget_used', 'INTEGER NOT NULL DEFAULT 0')):
                        if column not in {row[1] for row in conn.execute('PRAGMA table_info(sync_state)')}:
                            conn.execute('ALTER TABLE sync_state ADD COLUMN ' + column + ' ' + declaration)
                if version < 14:
                    if 'subtype' not in {row[1] for row in conn.execute('PRAGMA table_info(activities)')}:
                        conn.execute('ALTER TABLE activities ADD COLUMN subtype TEXT')
                if version < 16:
                    # C.1 字段级并发合并：additive 补字段时间戳列；老行保持 NULL（读时按行级
                    # updated_at/created_at 等价推导），绝不改写既有行、绝不 DROP。
                    # journal 表尚未存在的极老库（v1/v2，journal 于 v3 引入）跳过 ALTER：
                    # 下面的 executescript(BASE_SCHEMA) 会直接建含该列的新表（无历史行可回填）。
                    # journal.revision 自 v3 起已在表定义中（NOT NULL DEFAULT 0），老行天然为 0。
                    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if 'journal' in tables and 'field_stamps_json' not in {row[1] for row in conn.execute('PRAGMA table_info(journal)')}:
                        conn.execute('ALTER TABLE journal ADD COLUMN field_stamps_json TEXT')
                if version < 17:
                    # C.2 gear 字段级并发合并：additive 补行版本与字段时间戳列；既有行 revision
                    # 由 DEFAULT 0 天然回填、field_stamps_json 保持 NULL（读时按行级 created_at
                    # 等价推导并标 stamp_source='row'），绝不改写既有行、绝不 DROP。
                    # gear 表尚未存在的极老库（v1/v2）跳过 ALTER，由下面的
                    # executescript(BASE_SCHEMA) 直接建含新列的表（与 journal v16 同一写法）。
                    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if 'gear' in tables:
                        gear_cols = {row[1] for row in conn.execute('PRAGMA table_info(gear)')}
                        if 'revision' not in gear_cols:
                            conn.execute('ALTER TABLE gear ADD COLUMN revision INTEGER NOT NULL DEFAULT 0')
                        if 'field_stamps_json' not in gear_cols:
                            conn.execute('ALTER TABLE gear ADD COLUMN field_stamps_json TEXT')
                if version < 18:
                    # C.3 activities 字段级并发合并：只 additive 补逐字段时间戳列。
                    # activities.revision（乐观锁基线）与 activity_revisions（版本链）自 v2 起
                    # 就存在，本切片复用、不新建第二套锁/第二张版本表；既有行 revision 保持原值
                    # （已更正过的行不为 0），新列保持 NULL（读时按行级 imported_at 等价推导并
                    # 标 stamp_source='row'），绝不改写既有行、绝不 DROP。
                    # 极老库（activities 尚未建立）跳过 ALTER，由下面的
                    # executescript(BASE_SCHEMA) 直接建含新列的表（与 journal v16 / gear v17 同写法）。
                    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if 'activities' in tables and \
                            'field_stamps_json' not in {row[1] for row in conn.execute('PRAGMA table_info(activities)')}:
                        conn.execute('ALTER TABLE activities ADD COLUMN field_stamps_json TEXT')
                conn.executescript(BASE_SCHEMA)
            conn.execute('PRAGMA user_version=%d' % SCHEMA_VERSION)
        os.chmod(self.path, 0o600)

    def _backup_before_migration(self, conn, version):
        backup = self.path.with_name(self.path.name + '.bak-v%d' % version)
        if backup.exists():
            return
        dest = sqlite3.connect(str(backup))
        try:
            conn.backup(dest)
        finally:
            dest.close()
        os.chmod(backup, 0o600)

    @contextmanager
    def conn(self):
        conn = sqlite3.connect(str(self.path), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    # ---- 字段级加密辅助 ----

    def _vault(self):
        """字段加密密钥库。主密钥目录 = 数据库所在目录下的 FIELD_VAULT_SUBDIR，
        而不是进程 CWD：生产容器的工作目录随镜像重建，密钥一旦丢失，已加密的
        private_notes 将永久不可读（数据丢失，非可回滚故障）。数据库目录在生产是
        bind 挂载的持久卷，因此与 running.db 同生命周期、同备份集。
        密钥解析优先级沿用 key_vault：env GARMIN_KEY_SECRET → OS keyring → 0600 文件回退。
        与佳明连接密钥库目录不同，故 keyring/文件回退下是两把独立主密钥。"""
        if self._field_vault is None:
            self._field_vault = KeyVault(self.path.parent / FIELD_VAULT_SUBDIR,
                                         use_keyring=FIELD_ENCRYPTION_USE_KEYRING)
        return self._field_vault

    def _encrypt_if_enabled(self, value):
        """FIELD_ENCRYPTION_ENABLED 为 True 时加密；否则原样返回（零行为变化）。"""
        if value is None:
            return None
        if not FIELD_ENCRYPTION_ENABLED:
            return value
        return self._vault().encrypt_text(value)

    def _encrypt_snapshot(self, value):
        """快照专用、幂等：已是 enc:v1: 密文原样保留，历史明文补加密。
        用于 journal_revisions.prior_json——旗标开启后修订快照也不得残留明文。"""
        if value is None or not FIELD_ENCRYPTION_ENABLED:
            return value
        if value.startswith(ENC_PREFIX):
            return value
        return self._vault().encrypt_text(value)

    def _decrypt_if_needed(self, value):
        """双读：enc:v1: 密文解密；无前缀或 None 原样返回。
        解密失败 fail-closed：抛出明确 ValueError，绝不返回密文。"""
        if value is None:
            return None
        if not value.startswith(ENC_PREFIX):
            return value
        return self._vault().decrypt_text(value)

    def add(self, uid, activity, laps=None, app=None):
        activity = self._clean_activity(activity)
        with self.conn() as conn:
            row, created = self._add_in_conn(conn, uid, activity)
            if created and laps:
                for lap in laps:
                    self._insert_lap(conn, uid, row['id'], lap)
        # 训练完成事件外推 webhook（openGym 借鉴 B 切片）：事务已提交（with conn() 已退出），
        # 仅新建行触发；demo/非跑步源记录过滤；未配置/旗标关＝零调用、零线程。
        # 业务路径零网络 I/O（信号量 acquire_nowait＋daemon 线程投递，见 running/webhook.py）。
        if created and row.get('sport') == 'running' and row.get('source') != 'demo':
            try:
                from flask import current_app, has_app_context
                from . import webhook
                if app is None and has_app_context():
                    app = current_app._get_current_object()
                if app is None:
                    webhook.skip_missing_app()
                else:
                    webhook.deliver(app, row, uid)
            except Exception as exc:  # 外推失败不得影响已提交的活动
                import logging
                logging.getLogger(__name__).warning('webhook hook: %s', type(exc).__name__)
        return row, created

    def _clean_activity(self, activity):
        activity = dict(activity)
        activity['start_time'] = _normalize_start(activity['start_time'])
        for field in ('distance_m','duration_s','avg_hr','elevation_gain_m'):
            value = activity.get(field)
            activity[field] = float(value) if finite(value) and value >= 0 else None
        notes = activity.get('notes')
        activity['notes'] = notes if isinstance(notes, str) else None
        device = activity.get('device')
        if isinstance(device, str):
            device = device.strip()[:200]
            activity['device'] = device or None
        else:
            activity['device'] = None
        return activity

    def _add_in_conn(self, conn, uid, activity):
        # Alternate files of same session: conservative exact time + near distance/duration.
        # 去重口径不变：软删的导入仍按 sha 去重（恢复为后续切片）。
        duplicate = conn.execute("""SELECT * FROM activities WHERE user_id=? AND (
            (file_sha256 IS NOT NULL AND file_sha256=?) OR
            (garmin_activity_id IS NOT NULL AND garmin_activity_id=?) OR
            (start_time=? AND sport=? AND (source='demo')=(?='demo') AND abs(distance_m-?)<=1 AND abs(duration_s-?)<=1))""",
            (uid,activity.get('file_sha256'),activity.get('garmin_activity_id'),activity['start_time'],activity['sport'],activity['source'],activity['distance_m'],activity['duration_s'])).fetchone()
        if duplicate:
            return public_activity(duplicate), False
        columns = ('start_time','sport','distance_m','duration_s','avg_hr','elevation_gain_m','source','device','file_sha256','garmin_activity_id','notes','subtype')
        values = tuple(activity.get(k) for k in columns)
        now = datetime.now(timezone.utc).isoformat()
        if self._merge_enabled(activity=True):
            # C.3 旗标开：新建活动即记录各可更正字段时间戳（同一 imported_at 时刻），供后续
            # 409 字段级对账；关态不写该列（保持 NULL），INSERT 语句与旧版逐字节相同。
            columns += ('field_stamps_json',)
            values += (json.dumps({f: now for f in ACTIVITY_EDITABLE_FIELDS}, ensure_ascii=False),)
        cur = conn.execute('INSERT INTO activities (user_id,'+','.join(columns)+',imported_at) VALUES ('+','.join('?' for _ in range(len(columns) + 2))+')',
            (uid,)+values+(now,))
        row = conn.execute('SELECT * FROM activities WHERE id=?',(cur.lastrowid,)).fetchone()
        return public_activity(row), True

    def _insert_lap(self, conn, uid, aid, lap):
        def clean(value):
            return float(value) if finite(value) and value >= 0 else None
        conn.execute('INSERT INTO laps (user_id,activity_id,lap_index,start_time,distance_m,duration_s,avg_hr) VALUES (?,?,?,?,?,?,?)',
                     (uid, aid, int(lap['lap_index']), lap.get('start_time'),
                      clean(lap.get('distance_m')), clean(lap.get('duration_s')), clean(lap.get('avg_hr'))))

    def activity_laps(self, uid, aid):
        """本人活动的圈记录（lap_index 保序）；不存在/非本人/已软删 → None。"""
        with self.conn() as conn:
            if conn.execute('SELECT 1 FROM activities WHERE user_id=? AND id=? AND deleted_at IS NULL', (uid, aid)).fetchone() is None:
                return None
            return [dict(r) for r in conn.execute(
                'SELECT * FROM laps WHERE user_id=? AND activity_id=? ORDER BY lap_index', (uid, aid))]

    def add_manual(self, uid, payload, app=None):
        payload = dict(payload)
        if not str(payload.get('start_time') or '').strip():
            raise ValueError('开始时间必填')
        _check_notes(payload.get('notes'))
        payload['source'] = 'manual'
        payload['sport'] = 'running'
        # app 透传给 add：手工补录同样是「新建行」，必须走同一条外推契约。
        return self.add(uid, payload, app=app)

    def update_manual(self, uid, aid, payload, base_revision=None):
        """手工更正（活动表唯一的用户更正路径，设备来源记录只读）。
        C.3 字段级并发合并（ACTIVITY_FIELD_MERGE_ENABLED，默认关）：
        - 乐观锁基线复用既有 activities.revision（v2 起就有、本函数一直在 +1），
          **不新建第二套锁**；版本历史继续由既有 activity_revisions 承载，**不加第二张版本表**；
        - 开态且带 base_revision：同事务内比对行版本，不等 → RevisionConflict（409 载荷＝
          服务器现值全字段＋逐字段时间戳＋墓碑），且绝不写入、绝不产生修订快照；
        - 开态写入顺带维护 activities.field_stamps_json（值真的变了才刷新，未变沿用原时间戳）；
        - 关态（或旧客户端不带 base_revision）：比较、时间戳、新列写入全部跳过，
          UPDATE/INSERT 语句与响应逐字节等于基线。"""
        payload = dict(payload)
        fields = ACTIVITY_EDITABLE_FIELDS
        if not any(key in payload for key in fields):
            raise ValueError('没有可更正的字段')
        if 'start_time' in payload and not str(payload.get('start_time') or '').strip():
            raise ValueError('开始时间不能为空')
        if 'notes' in payload:
            _check_notes(payload.get('notes'))
        merge = self._merge_enabled(activity=True)
        with self.conn() as conn:
            row = conn.execute('SELECT * FROM activities WHERE user_id=? AND id=?', (uid, aid)).fetchone()
            if row is None:
                return None
            if row['source'] != 'manual':
                raise DeviceSourceError('设备记录（FIT/佳明导入）只读，不能手工更正')
            # 乐观锁在「行可读、来源可更正」之后、软删判定之前：陈旧基线命中已删除行时同样进
            # 409（墓碑随载荷呈现，前端据此走「删除保持删除」），与 gear 退役同一口径。
            # 不带 base_revision 的旧客户端在此处直接落到原路径，行为零变化。
            if merge and base_revision is not None and int(base_revision) != row['revision']:
                raise RevisionConflict(self._conflict_payload(row, ACTIVITY_EDITABLE_FIELDS),
                                       '该活动已被其他端更新，需要字段级合并')
            if row['deleted_at'] is not None:
                return None
            current = {key: row[key] for key in fields}
            if 'start_time' in payload:
                current['start_time'] = _normalize_start(payload['start_time'])
            for field in ('distance_m', 'duration_s', 'avg_hr'):
                if field in payload:
                    value = payload[field]
                    current[field] = float(value) if finite(value) and value >= 0 else None
            if 'notes' in payload:
                notes = payload['notes']
                current['notes'] = notes if isinstance(notes, str) else None
            # 更正留版本：改前快照旧值（含更正前版本号）——既有 activity_revisions 链原样复用，
            # prior_json 结构不因本切片改变（关态逐字节一致，开态也不多一个键）。
            prior = {key: row[key] for key in fields + ('revision',)}
            now = datetime.now(timezone.utc).isoformat()
            conn.execute('INSERT INTO activity_revisions (activity_id,user_id,changed_at,prior_json) VALUES (?,?,?,?)',
                         (aid, uid, now, json.dumps(prior, ensure_ascii=False)))
            sets = 'start_time=?,distance_m=?,duration_s=?,avg_hr=?,notes=?,revision=revision+1'
            params = [current['start_time'], current['distance_m'], current['duration_s'],
                      current['avg_hr'], current['notes']]
            if merge:
                # 字段级时间戳：值真的变了才刷新，未变的字段保留原时间戳（合并时才能判较新编辑者）。
                # 数值列用 _field_changed 的容差判定——km↔m、分钟↔秒 往返换算的浮点噪声不算改过。
                # 快照 changed_at 与时间戳同一个 now：历史与时间戳天然一致（可被测试对账）。
                previous, _ = self._row_stamps(row, ACTIVITY_EDITABLE_FIELDS)
                stamps = {key: (now if _field_changed(current[key], row[key]) else previous[key])
                          for key in ACTIVITY_EDITABLE_FIELDS}
                sets += ',field_stamps_json=?'
                params.append(json.dumps(stamps, ensure_ascii=False))
            conn.execute('UPDATE activities SET %s WHERE user_id=? AND id=?' % sets,
                         params + [uid, aid])
            updated = conn.execute('SELECT * FROM activities WHERE user_id=? AND id=?', (uid, aid)).fetchone()
        return public_activity(updated)

    def soft_delete(self, uid, aid, base_revision=None):
        """本人任意来源活动可软删。True=已删；False=已删过；None=不存在/非本人。
        C.3 开态：删除同样受乐观锁保护（陈旧基线 → 409 回传当前状态与墓碑，由人确认后再删，
        破坏性操作不自动合并、不自动重试），成功删除 revision+1 使「删后再来的陈旧更正」必进
        409 墓碑分支；关态：读列、UPDATE 语句与响应逐字节等于基线（不 bump revision）。"""
        merge = self._merge_enabled(activity=True)
        with self.conn() as conn:
            if merge:
                row = conn.execute('SELECT * FROM activities WHERE user_id=? AND id=?', (uid, aid)).fetchone()
                if row is None:
                    return None
                if row['deleted_at'] is not None:
                    return False
                if base_revision is not None and int(base_revision) != row['revision']:
                    raise RevisionConflict(self._conflict_payload(row, ACTIVITY_EDITABLE_FIELDS),
                                           '该活动已被其他端更新，删除需人工确认')
                conn.execute('UPDATE activities SET deleted_at=?,revision=revision+1 WHERE user_id=? AND id=?',
                             (datetime.now(timezone.utc).isoformat(), uid, aid))
                return True
            row = conn.execute('SELECT deleted_at FROM activities WHERE user_id=? AND id=?', (uid, aid)).fetchone()
            if row is None:
                return None
            if row['deleted_at'] is not None:
                return False
            conn.execute('UPDATE activities SET deleted_at=? WHERE user_id=? AND id=?',
                         (datetime.now(timezone.utc).isoformat(), uid, aid))
        return True

    def revisions(self, uid, aid):
        """本人该活动的更正历史（owner 双条件）；软删后历史仍保留。"""
        with self.conn() as conn:
            if conn.execute('SELECT 1 FROM activities WHERE user_id=? AND id=?', (uid, aid)).fetchone() is None:
                return None
            rows = [dict(r) for r in conn.execute(
                'SELECT id,activity_id,changed_at,prior_json FROM activity_revisions WHERE user_id=? AND activity_id=? ORDER BY id',
                (uid, aid))]
        return rows

    def activities(self, uid, limit=500, offset=0, subtype=None, with_track_flags=False):
        """本人未软删活动（start_time DESC）。subtype=None → SQL 与既有完全一致（零行为变化）；
        'unclassified' → subtype IS NULL；其余 → 精确匹配（owner 作用域内过滤）。
        with_track_flags=True → 每行附 has_track（activity_tracks 存在性，LEFT JOIN 不增行）；
        默认 False → 返回形状与既有完全一致（零行为变化）。"""
        with self.conn() as conn:
            base = ('SELECT a.*' + (', (t.activity_id IS NOT NULL) AS has_track' if with_track_flags else '')
                    + ' FROM activities a'
                    + (' LEFT JOIN activity_tracks t ON t.user_id=a.user_id AND t.activity_id=a.id'
                       if with_track_flags else '')
                    + ' WHERE a.user_id=? AND a.deleted_at IS NULL')
            params = [uid]
            if subtype is None:
                rows = conn.execute(base + ' ORDER BY a.start_time DESC,a.id DESC LIMIT ? OFFSET ?',
                                    params + [limit, offset]).fetchall()
            elif subtype == 'unclassified':
                rows = conn.execute(base + ' AND a.subtype IS NULL ORDER BY a.start_time DESC,a.id DESC LIMIT ? OFFSET ?',
                                    params + [limit, offset]).fetchall()
            else:
                rows = conn.execute(base + ' AND a.subtype=? ORDER BY a.start_time DESC,a.id DESC LIMIT ? OFFSET ?',
                                    params + [subtype, limit, offset]).fetchall()
        out = []
        for r in rows:
            d = public_activity(r)
            if with_track_flags:
                d['has_track'] = bool(d.get('has_track'))   # SQLite 0/1 → 严格布尔（API 序列化 true/false）
            out.append(d)
        return out

    def activity(self, uid, aid):
        with self.conn() as conn:
            row = conn.execute('SELECT * FROM activities WHERE user_id=? AND id=? AND deleted_at IS NULL', (uid,aid)).fetchone()
        return public_activity(row) if row else None

    # ---- 健康分片 health_shards（三连切片C）：additive 新表、仅本人、按日/指标 upsert ----

    def save_health_shard(self, uid, garmin_date, metric, value, imported_at=None):
        """持久化单日健康分片（additive upsert）。
        garmin_date 须为 ISO 日期（YYYY-MM-DD）；metric 须为 HEALTH_METRICS 之一；
        value 须为 JSON 可序列化的 dict（空 dict 拒绝——不存无信息分片）。
        幂等：同 (user_id, garmin_date, metric) 覆盖 value_json/imported_at。返回 True。"""
        from .health_shards import HEALTH_METRICS, clean_garmin_date
        d = clean_garmin_date(garmin_date)
        if metric not in HEALTH_METRICS:
            raise ValueError('未知的健康指标')
        if not isinstance(value, dict) or not value:
            raise ValueError('健康分片值须为非空 JSON 对象')
        imported_at = imported_at or datetime.now(timezone.utc).isoformat()
        with self.conn() as conn:
            conn.execute(
                'INSERT INTO health_shards (user_id, garmin_date, metric, value_json, imported_at) '
                'VALUES (?,?,?,?,?) '
                'ON CONFLICT(user_id, garmin_date, metric) DO UPDATE SET '
                'value_json=excluded.value_json, imported_at=excluded.imported_at',
                (uid, d, metric, json.dumps(value, ensure_ascii=False, sort_keys=True), imported_at))
        return True

    def health_shards(self, uid, start_date=None, end_date=None):
        """本人健康分片（owner 作用域）。start_date/end_date 为 ISO 日期（含端点），
        None 表示不限。返回按 (garmin_date, metric) 排序的 dict 列表。"""
        from .health_shards import clean_garmin_date
        sql = 'SELECT garmin_date, metric, value_json, imported_at FROM health_shards WHERE user_id=?'
        params = [uid]
        if start_date is not None:
            sql += ' AND garmin_date>=?'
            params.append(clean_garmin_date(start_date))
        if end_date is not None:
            sql += ' AND garmin_date<=?'
            params.append(clean_garmin_date(end_date))
        sql += ' ORDER BY garmin_date, metric'
        with self.conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            try:
                item['value'] = json.loads(item.pop('value_json'))
            except Exception:
                item['value'] = {}
                item.pop('value_json', None)
            out.append(item)
        return out

    # ---- 轨迹 activity_tracks（P2 第五切片）：additive、仅本人、软删不返回 ----

    def save_track(self, uid, aid, points):
        """持久化抽稀轨迹点（2..MAX_TRACK_POINTS）。仅本人未软删活动；否则 None。"""
        from .track_map import MAX_TRACK_POINTS
        if not isinstance(points, list) or not 2 <= len(points) <= MAX_TRACK_POINTS:
            raise ValueError('轨迹点数无效')
        now = datetime.now(timezone.utc).isoformat()
        payload = json.dumps(points, ensure_ascii=False, separators=(',', ':'))
        with self.conn() as conn:
            if conn.execute('SELECT 1 FROM activities WHERE user_id=? AND id=? AND deleted_at IS NULL',
                            (uid, aid)).fetchone() is None:
                return None
            conn.execute('INSERT OR REPLACE INTO activity_tracks (user_id,activity_id,points_json,point_count,created_at) '
                         'VALUES (?,?,?,?,?)', (uid, aid, payload, len(points), now))
        return {'activity_id': aid, 'point_count': len(points), 'created_at': now}

    def activity_track(self, uid, aid):
        """本人未软删活动的轨迹；无轨迹/非本人/软删 → None。"""
        with self.conn() as conn:
            row = conn.execute(
                'SELECT t.points_json,t.point_count,t.created_at FROM activity_tracks t '
                'JOIN activities a ON a.user_id=t.user_id AND a.id=t.activity_id '
                'WHERE t.user_id=? AND t.activity_id=? AND a.deleted_at IS NULL', (uid, aid)).fetchone()
        if row is None:
            return None
        return {'points': json.loads(row['points_json']),
                'point_count': row['point_count'], 'created_at': row['created_at']}

    # ---- 分面图指标 activity_metrics（P2 缺口批切片③）：additive、仅本人、软删不返回 ----

    def save_metrics(self, uid, aid, samples):
        """持久化等距采样指标序列（2..MAX_METRIC_SAMPLES）。仅本人未软删活动；否则 None。"""
        from .track_map import MAX_METRIC_SAMPLES
        if not isinstance(samples, list) or not 2 <= len(samples) <= MAX_METRIC_SAMPLES:
            raise ValueError('指标采样点数无效')
        now = datetime.now(timezone.utc).isoformat()
        payload = json.dumps(samples, ensure_ascii=False, separators=(',', ':'))
        with self.conn() as conn:
            if conn.execute('SELECT 1 FROM activities WHERE user_id=? AND id=? AND deleted_at IS NULL',
                            (uid, aid)).fetchone() is None:
                return None
            conn.execute('INSERT OR REPLACE INTO activity_metrics (user_id,activity_id,samples_json,sample_count,axis,created_at) '
                         'VALUES (?,?,?,?,?,?)', (uid, aid, payload, len(samples), 'distance', now))
        return {'activity_id': aid, 'sample_count': len(samples), 'axis': 'distance', 'created_at': now}

    def activity_metrics(self, uid, aid):
        """本人未软删活动的指标序列；无指标/非本人/软删 → None。"""
        with self.conn() as conn:
            row = conn.execute(
                'SELECT m.samples_json,m.sample_count,m.axis,m.created_at FROM activity_metrics m '
                'JOIN activities a ON a.user_id=m.user_id AND a.id=m.activity_id '
                'WHERE m.user_id=? AND m.activity_id=? AND a.deleted_at IS NULL', (uid, aid)).fetchone()
        if row is None:
            return None
        return {'samples': json.loads(row['samples_json']), 'sample_count': row['sample_count'],
                'axis': row['axis'], 'created_at': row['created_at']}

    def enrich_activity(self, uid, aid, subtype=None, laps=None, track_points=None,
                        metric_samples=None, garmin_activity_id=None, elevation_gain_m=None):
        """切片A（自动同步 FIT 补导入）：补全既有行，绝不覆盖已有值：
        - garmin_activity_id 给定且与行不匹配 → 不动（去重命中可能是模糊匹配/同 sha，不能乱补）；
        - subtype 仅当行现为 NULL（不覆盖、不推断）；
        - laps 仅当行无圈记录；track/metrics 仅当未存过；
        - r25：elevation_gain_m 仅当行现为 NULL 才补——已非 NULL 的行（GPX 逐点累加算过爬升的、
          手工填过的）一律不改写。0.0 是设备真值（`_clean_activity` 同款语义），照补不误，
          故判定用 `is None`，绝不用真值判断。入参 None（缺测/关态）→ 什么都不写。
        - 任一补全发生 → source 标 'garmin_api'（行现为 FIT 支撑）。
        返回补全字段数（0＝无可补全）。仅本人未软删活动。"""
        from .track_map import MAX_TRACK_POINTS, MAX_METRIC_SAMPLES
        with self.conn() as conn:
            row = conn.execute(
                'SELECT subtype, garmin_activity_id, elevation_gain_m FROM activities '
                'WHERE user_id=? AND id=? AND deleted_at IS NULL', (uid, aid)).fetchone()
            if row is None:
                return 0
            if garmin_activity_id is not None and (row['garmin_activity_id'] or '') != str(garmin_activity_id):
                return 0
            enriched = 0
            if subtype is not None and row['subtype'] is None:
                conn.execute('UPDATE activities SET subtype=? WHERE user_id=? AND id=? AND subtype IS NULL',
                             (subtype, uid, aid))
                enriched += 1
            if elevation_gain_m is not None and row['elevation_gain_m'] is None:
                gain = float(elevation_gain_m) if finite(elevation_gain_m) and elevation_gain_m >= 0 else None
                if gain is not None:
                    # 同一 NULL 守卫写进 WHERE：并发下两个补采同时命中也只有一方落值（幂等）。
                    conn.execute('UPDATE activities SET elevation_gain_m=? '
                                 'WHERE user_id=? AND id=? AND elevation_gain_m IS NULL',
                                 (gain, uid, aid))
                    enriched += 1
            has_laps = conn.execute('SELECT 1 FROM laps WHERE user_id=? AND activity_id=? LIMIT 1',
                                    (uid, aid)).fetchone()
            if not has_laps and laps:
                for lap in laps:
                    self._insert_lap(conn, uid, aid, lap)
                enriched += 1
            has_track = conn.execute('SELECT 1 FROM activity_tracks WHERE user_id=? AND activity_id=?',
                                     (uid, aid)).fetchone()
            if not has_track and isinstance(track_points, list) and 2 <= len(track_points) <= MAX_TRACK_POINTS:
                now = datetime.now(timezone.utc).isoformat()
                conn.execute('INSERT INTO activity_tracks (user_id,activity_id,points_json,point_count,created_at) '
                             'VALUES (?,?,?,?,?)',
                             (uid, aid, json.dumps(track_points, ensure_ascii=False, separators=(',', ':')),
                              len(track_points), now))
                enriched += 1
            has_metrics = conn.execute('SELECT 1 FROM activity_metrics WHERE user_id=? AND activity_id=?',
                                       (uid, aid)).fetchone()
            if not has_metrics and isinstance(metric_samples, list) and 2 <= len(metric_samples) <= MAX_METRIC_SAMPLES:
                now = datetime.now(timezone.utc).isoformat()
                conn.execute('INSERT INTO activity_metrics (user_id,activity_id,samples_json,sample_count,axis,created_at) '
                             'VALUES (?,?,?,?,?,?)',
                             (uid, aid, json.dumps(metric_samples, ensure_ascii=False, separators=(',', ':')),
                              len(metric_samples), 'distance', now))
                enriched += 1
            if enriched:
                conn.execute("UPDATE activities SET source='garmin_api' WHERE user_id=? AND id=?", (uid, aid))
            return enriched

    # ---- 区间阈值 zone_thresholds（P2 缺口批切片⑥）：本人版本化、append-only、仅本人 ----

    def save_zone_thresholds(self, uid, kind, boundaries, effective_from=None):
        """保存本人定义的区间边界新版本（旧版本保留可追溯）。阈值由本人定义，算法不生成。
        kind ∈ hr/pace；boundaries 严格升序有限正数（2..12 个）；
        effective_from 缺省为北京今日。返回版本 dict。"""
        from .zone_analysis import validate_boundaries
        bounds = validate_boundaries(kind, boundaries)
        if effective_from is None:
            effective_from = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
        else:
            effective_from = _check_date(effective_from, '生效日期')
        now = datetime.now(timezone.utc).isoformat()
        with self.conn() as conn:
            version = conn.execute('SELECT COALESCE(MAX(version),0)+1 FROM zone_thresholds '
                                   'WHERE user_id=? AND kind=?', (uid, kind)).fetchone()[0]
            conn.execute('INSERT INTO zone_thresholds (user_id,kind,version,effective_from,boundaries_json,created_at) '
                         'VALUES (?,?,?,?,?,?)',
                         (uid, kind, version, effective_from, json.dumps(bounds), now))
        return {'kind': kind, 'version': version, 'effective_from': effective_from,
                'boundaries': bounds, 'created_at': now}

    def zone_thresholds(self, uid, kind=None):
        """本人阈值版本列表（同 kind 新版在前）；kind=None 返回全部。"""
        sql = 'SELECT kind,version,effective_from,boundaries_json,created_at FROM zone_thresholds WHERE user_id=?'
        params = [uid]
        if kind is not None:
            sql += ' AND kind=?'
            params.append(kind)
        sql += ' ORDER BY kind, version DESC'
        with self.conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d['boundaries'] = json.loads(d.pop('boundaries_json'))
            out.append(d)
        return out

    def select_zone_threshold(self, uid, kind, at_date):
        """按活动日期（YYYY-MM-DD，北京）选用阈值：effective_from≤at_date 中取
        max(effective_from, version)；活动早于全部版本 → 沿用最早版本（本人定义追溯适用）。
        无版本 → None（不分区，不编造阈值）。"""
        versions = self.zone_thresholds(uid, kind)
        if not versions:
            return None
        eligible = [v for v in versions if v['effective_from'] <= at_date]
        if eligible:
            return max(eligible, key=lambda v: (v['effective_from'], v['version']))
        return min(versions, key=lambda v: (v['effective_from'], v['version']))

    # ---- 训练计划草案 training_plan（P3 缺口批切片⑨）：owner 隔离、版本化、软删可审计 ----

    def save_plan(self, uid, plan, diff=None):
        """保存计划新版本（旧版本保留可追溯；版本单调递增、不复用）。
        status 恒为 draft（确认走 confirm_plan）；diff 为本版本相对上一版本的变更列表。
        返回当前版本 dict（version/status/plan/diff/created_at/confirmed_at）。"""
        now = datetime.now(timezone.utc).isoformat()
        with self.conn() as conn:
            version = conn.execute('SELECT COALESCE(MAX(version),0)+1 FROM training_plan '
                                   'WHERE user_id=?', (uid,)).fetchone()[0]
            conn.execute('INSERT INTO training_plan (user_id,version,plan_json,status,diff_json,created_at) '
                         'VALUES (?,?,?,?,?,?)',
                         (uid, version, json.dumps(plan, ensure_ascii=False), 'draft',
                          json.dumps(diff, ensure_ascii=False) if diff is not None else None, now))
        return self.current_plan(uid)

    def current_plan(self, uid):
        """当前版本＝最新未软删（max version）；无 → None。"""
        with self.conn() as conn:
            row = conn.execute('SELECT * FROM training_plan WHERE user_id=? AND deleted_at IS NULL '
                               'ORDER BY version DESC LIMIT 1', (uid,)).fetchone()
        return self._plan_row(row) if row else None

    def plan_versions(self, uid):
        """本人全部版本（含软删，审计用），新版在前。"""
        with self.conn() as conn:
            rows = conn.execute('SELECT version,status,created_at,confirmed_at,deleted_at '
                                'FROM training_plan WHERE user_id=? ORDER BY version DESC',
                                (uid,)).fetchall()
        return [{'version': r['version'], 'status': r['status'], 'created_at': r['created_at'],
                 'confirmed_at': r['confirmed_at'], 'deleted': r['deleted_at'] is not None}
                for r in rows]

    def confirm_plan(self, uid):
        """确认当前版本 → status=confirmed＋confirmed_at。无版本 → None；已确认 → False。"""
        with self.conn() as conn:
            row = conn.execute('SELECT * FROM training_plan WHERE user_id=? AND deleted_at IS NULL '
                               'ORDER BY version DESC LIMIT 1', (uid,)).fetchone()
            if row is None:
                return None
            if row['status'] == 'confirmed':
                return False
            now = datetime.now(timezone.utc).isoformat()
            conn.execute('UPDATE training_plan SET status=?, confirmed_at=? WHERE user_id=? AND id=?',
                         ('confirmed', now, uid, row['id']))
        return self.current_plan(uid)

    def undo_plan(self, uid):
        """撤销：软删当前版本（行保留可审计），回退到上一版本。
        无版本或无上一版本 → None。返回当前版本 dict＋undone_version。"""
        with self.conn() as conn:
            rows = conn.execute('SELECT id,version FROM training_plan WHERE user_id=? '
                                'AND deleted_at IS NULL ORDER BY version DESC', (uid,)).fetchall()
            if len(rows) < 2:
                return None
            undone = rows[0]
            conn.execute('UPDATE training_plan SET deleted_at=? WHERE user_id=? AND id=?',
                         (datetime.now(timezone.utc).isoformat(), uid, undone['id']))
        current = self.current_plan(uid)
        if current is None:
            return None
        return dict(current, undone_version=undone['version'])

    @staticmethod
    def _plan_row(row):
        d = dict(row)
        d['plan'] = json.loads(d.pop('plan_json'))
        d['diff'] = json.loads(d['diff_json']) if d.get('diff_json') else []
        d.pop('diff_json')
        return d

    # ---- 佳明导出 ZIP 后台导入任务 garmin_import_jobs（P3 缺口批切片⑩）：owner 隔离、计数、error 脱敏 ----

    def create_garmin_job(self, uid):
        """建 pending 任务（服务端随机 id＝uuid4 hex，128 位不可猜）；返回 job_id。"""
        import uuid
        now = datetime.now(timezone.utc).isoformat()
        job_id = uuid.uuid4().hex
        with self.conn() as conn:
            conn.execute('INSERT INTO garmin_import_jobs (id,user_id,status,total,processed,imported,duplicate,skipped,failed,created_at) '
                         'VALUES (?,?,?,?,0,0,0,0,0,?)', (job_id, uid, 'pending', 0, now))
        return job_id

    def active_garmin_job(self, uid):
        """本人进行中任务（pending/running）的 job_id；无 → None。同 uid 重复提交据此拒绝（409）。"""
        with self.conn() as conn:
            row = conn.execute("SELECT id FROM garmin_import_jobs WHERE user_id=? "
                               "AND status IN ('pending','running') ORDER BY created_at DESC, id DESC LIMIT 1",
                               (uid,)).fetchone()
        return row['id'] if row else None

    def get_garmin_job(self, uid, job_id):
        """本人任务进度（owner 双条件）；不存在/非本人 → None（404，不泄露存在性）。"""
        with self.conn() as conn:
            row = conn.execute('SELECT * FROM garmin_import_jobs WHERE user_id=? AND id=?',
                               (uid, job_id)).fetchone()
        if row is None:
            return None
        d = dict(row)
        d['failures'] = json.loads(d.pop('failures_json')) if d.get('failures_json') else []
        return d

    def update_garmin_job(self, job_id, **fields):
        """后台线程内部更新（不校验 uid：job_id 为服务端随机 128 位，客户端不可猜、不可伪造）。"""
        allowed = ('status', 'total', 'processed', 'imported', 'duplicate',
                   'skipped', 'failed', 'error', 'failures_json', 'finished_at')
        keys = [k for k in fields if k in allowed]
        if not keys:
            return
        with self.conn() as conn:
            conn.execute('UPDATE garmin_import_jobs SET ' + ','.join(k + '=?' for k in keys) + ' WHERE id=?',
                         tuple(fields[k] for k in keys) + (job_id,))

    def finish_garmin_job(self, job_id, status, **fields):
        """终态（done/failed）＋finished_at。"""
        fields['status'] = status
        fields['finished_at'] = datetime.now(timezone.utc).isoformat()
        self.update_garmin_job(job_id, **fields)

    # ---- 入门动作视频库授权元数据 video_asset（P3 缺口批切片⑧）：owner 隔离、只存元数据不存视频字节 ----
    # 到期（license_expiry < now）或 hidden 的条目对普通用户不可见（不返回/不播放）；
    # 媒体服务按 id 解析 rel_path 后做 containment，就地流式读取（零拷贝）。

    _VIDEO_VISIBLE_SQL = 'hidden=0 AND (license_expiry IS NULL OR license_expiry>=?)'

    def _video_insert(self, conn, uid, item):
        conn.execute(
            'INSERT INTO video_asset (id,user_id,category,title,rel_path,format,angle,text_alt,'
            'source,author,consent_ref,license_expiry,hidden,created_at) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (item['id'], uid, item['category'], item['title'], item['rel_path'],
             item['format'], item['angle'], item['text_alt'], item['source'],
             item['author'], item['consent_ref'], item['license_expiry'],
             1 if item['hidden'] else 0, datetime.now(timezone.utc).isoformat()))

    def add_video_asset(self, uid, entry):
        """新增单条目录条目（id 服务端随机生成）；校验失败 → ValueError。
        返回完整行（含 hidden/到期条目，供调用方管理）；可见性由 video_assets/video_asset 判定。"""
        from .video_library import normalize_entry
        item = normalize_entry(entry)
        with self.conn() as conn:
            self._video_insert(conn, uid, item)
        return self._video_raw(uid, item['id'])

    def import_video_catalog(self, uid, entries):
        """批量导入目录（幂等：同 owner 同 rel_path 跳过）。返回 (added, skipped)。"""
        from .video_library import normalize_entry
        added = skipped = 0
        with self.conn() as conn:
            existing = {r[0] for r in conn.execute(
                'SELECT rel_path FROM video_asset WHERE user_id=?', (uid,))}
            for e in entries:
                item = normalize_entry(e)
                if item['rel_path'] in existing:
                    skipped += 1
                    continue
                self._video_insert(conn, uid, item)
                existing.add(item['rel_path'])
                added += 1
        return added, skipped

    def video_assets(self, uid, now=None):
        """本人全部可见条目（hidden/到期不返回）；带计算状态 status。
        顺序：category → title → id（确定性）。now 缺省＝当前 UTC。"""
        now_iso = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        with self.conn() as conn:
            rows = conn.execute(
                'SELECT * FROM video_asset WHERE user_id=? AND ' + self._VIDEO_VISIBLE_SQL +
                ' ORDER BY category, title, id', (uid, now_iso)).fetchall()
        return [self._video_row(r, now) for r in rows]

    def video_asset(self, uid, vid, now=None):
        """单条可见条目；不存在/hidden/到期 → None（到期自动下架：不返回）。"""
        now_iso = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        with self.conn() as conn:
            row = conn.execute(
                'SELECT * FROM video_asset WHERE user_id=? AND id=? AND ' + self._VIDEO_VISIBLE_SQL,
                (uid, vid, now_iso)).fetchone()
        return self._video_row(row, now) if row else None

    def set_video_hidden(self, uid, vid, hidden):
        """软下架/恢复（行保留可审计）。无此条目 → None。返回完整行（含隐藏态）。"""
        with self.conn() as conn:
            cur = conn.execute('UPDATE video_asset SET hidden=? WHERE user_id=? AND id=?',
                               (1 if hidden else 0, uid, vid))
            if cur.rowcount == 0:
                return None
        return self._video_raw(uid, vid)

    def _video_raw(self, uid, vid):
        """本人任意状态行（不过滤 hidden/到期；仅 owner 隔离）。无 → None。"""
        with self.conn() as conn:
            row = conn.execute('SELECT * FROM video_asset WHERE user_id=? AND id=?',
                               (uid, vid)).fetchone()
        return self._video_row(row) if row else None

    @staticmethod
    def _video_row(row, now=None):
        from .video_library import entry_status
        d = dict(row)
        d['hidden'] = bool(d['hidden'])
        d['status'] = entry_status(d, now)
        return d

    # ---- 收藏路线 saved_routes（P2 缺口批切片②）：命名轨迹快照、仅本人、源软删后留存 ----

    def save_route(self, uid, name, source_activity_id, points):
        """收藏本人未软删活动的轨迹快照（距离/爬升随活动摘要冻结）。返回路线 dict。"""
        name = str(name or '').strip()
        if not name:
            raise ValueError('路线名称必填')
        if len(name) > MAX_ROUTE_NAME:
            raise ValueError('路线名称不能超过 %d 字' % MAX_ROUTE_NAME)
        if not isinstance(points, list) or len(points) < 2:
            raise ValueError('轨迹为空，无法收藏路线')
        now = datetime.now(timezone.utc).isoformat()
        with self.conn() as conn:
            act = conn.execute('SELECT distance_m,elevation_gain_m FROM activities '
                               'WHERE user_id=? AND id=? AND deleted_at IS NULL',
                               (uid, source_activity_id)).fetchone()
            if act is None:
                raise ValueError('活动不存在')
            cur = conn.execute('INSERT INTO saved_routes (user_id,name,source_activity_id,points_json,point_count,distance_m,elevation_gain_m,created_at) '
                               'VALUES (?,?,?,?,?,?,?,?)',
                               (uid, name, source_activity_id, json.dumps(points), len(points),
                                act['distance_m'], act['elevation_gain_m'], now))
            rid = cur.lastrowid
        return self.route(uid, rid)

    def routes(self, uid):
        """本人收藏路线列表（新→旧；不含点集，详情另取）。"""
        with self.conn() as conn:
            rows = conn.execute('SELECT id,name,source_activity_id,point_count,distance_m,elevation_gain_m,created_at '
                                'FROM saved_routes WHERE user_id=? ORDER BY id DESC', (uid,)).fetchall()
        return [dict(r) for r in rows]

    def route(self, uid, rid):
        """本人单条路线（含点集）；非本人/不存在 → None。"""
        with self.conn() as conn:
            row = conn.execute('SELECT * FROM saved_routes WHERE user_id=? AND id=?', (uid, rid)).fetchone()
        if row is None:
            return None
        out = dict(row)
        out['points'] = json.loads(out.pop('points_json'))
        return out

    def delete_route(self, uid, rid):
        """取消收藏（仅删快照，不动源活动）。True=已删；False=不存在/非本人。"""
        with self.conn() as conn:
            cur = conn.execute('DELETE FROM saved_routes WHERE user_id=? AND id=?', (uid, rid))
            return cur.rowcount > 0

    # ---- 跑鞋 gear（P2 第二切片）：复合键同主、关联唯一、里程按未删关联求和 ----

    def add_gear(self, uid, payload):
        fields = _gear_fields(payload, creating=True)
        now = datetime.now(timezone.utc).isoformat()
        merge = self._merge_enabled(gear=True)
        # 旗标开：新建即记录各字段时间戳（同一 now），供后续 409 字段级对账；旗标关：不写该列。
        columns = 'user_id,name,brand_model,started_on,notes,max_distance_km,created_at'
        values = [uid, fields['name'], fields['brand_model'], fields['started_on'], fields['notes'],
                  fields['max_distance_km'], now]
        if merge:
            columns += ',field_stamps_json'
            values.append(json.dumps({f: now for f in GEAR_EDITABLE_FIELDS}, ensure_ascii=False))
        with self.conn() as conn:
            cur = conn.execute('INSERT INTO gear (%s) VALUES (%s)' % (columns, ','.join('?' * len(values))), values)
            row = conn.execute('SELECT * FROM gear WHERE user_id=? AND id=?', (uid, cur.lastrowid)).fetchone()
            gear = self._gear_with_stats(conn, uid, dict(row))
        return gear

    def update_gear(self, uid, gid, payload, base_revision=None):
        if not any(key in payload for key in GEAR_EDITABLE_FIELDS):
            raise ValueError('没有可更新的字段')
        merge = self._merge_enabled(gear=True)
        with self.conn() as conn:
            row = conn.execute('SELECT * FROM gear WHERE user_id=? AND id=?', (uid, gid)).fetchone()
            if row is None:
                return None
            # 乐观锁（仅旗标开、且客户端带 base_revision 时启用，与 journal 同款）：同事务内比对
            # 行版本，不等 → 409 且绝不写入。陈旧基线命中已退役行时同样进 409——墓碑随载荷呈现，
            # 前端据此走「退役保持退役、绝不复活」；不带 base_revision 的旧客户端逐字节走原路径。
            if merge and base_revision is not None and int(base_revision) != row['revision']:
                raise RevisionConflict(self._conflict_payload(row, GEAR_EDITABLE_FIELDS, ('retired_on',)),
                                       '该跑鞋已被其他端更新，需要字段级合并')
            if row['deleted_at'] is not None:
                return None
            merged = {key: row[key] for key in GEAR_EDITABLE_FIELDS}
            merged.update({key: payload[key] for key in merged if key in payload})
            fields = _gear_fields(merged, creating=False)
            sets = 'name=?,brand_model=?,started_on=?,notes=?,max_distance_km=?'
            params = [fields['name'], fields['brand_model'], fields['started_on'],
                      fields['notes'], fields['max_distance_km']]
            if merge:
                # 字段级时间戳：值真的变了才刷新，未变的字段保留原时间戳（合并时才能判较新编辑者）。
                # 比对用校验后的最终值与行内旧值（gear 无加密列，两侧皆明文，无密文误判问题）。
                previous, _ = self._row_stamps(row, GEAR_EDITABLE_FIELDS)
                now = datetime.now(timezone.utc).isoformat()
                stamps = {key: (now if fields[key] != row[key] else previous[key])
                          for key in GEAR_EDITABLE_FIELDS}
                sets += ',revision=revision+1,field_stamps_json=?'
                params.append(json.dumps(stamps, ensure_ascii=False))
            conn.execute('UPDATE gear SET %s WHERE user_id=? AND id=?' % sets, params + [uid, gid])
            updated = conn.execute('SELECT * FROM gear WHERE user_id=? AND id=?', (uid, gid)).fetchone()
            gear = self._gear_with_stats(conn, uid, dict(updated))
        return gear

    def retire_gear(self, uid, gid, retired_on=None, base_revision=None):
        """退役=软删可审计：行保留、retired_on/deleted_at 落痕；历史关联与里程仍可查。
        旗标开时同样受乐观锁保护：陈旧基线 → 409 回传当前状态，由人确认后再退役
        （破坏性操作不自动合并、不自动重试，与 journal 删除同一口径）；成功退役 revision+1。"""
        if retired_on is not None:
            retired_on = _check_date(retired_on, '退役日期')
        merge = self._merge_enabled(gear=True)
        with self.conn() as conn:
            if merge:
                row = conn.execute('SELECT * FROM gear WHERE user_id=? AND id=?', (uid, gid)).fetchone()
                if row is None:
                    return None
                if row['deleted_at'] is not None:
                    return False
                if base_revision is not None and int(base_revision) != row['revision']:
                    raise RevisionConflict(self._conflict_payload(row, GEAR_EDITABLE_FIELDS, ('retired_on',)),
                                           '该跑鞋已被其他端更新，退役需人工确认')
                now = datetime.now(timezone.utc)
                conn.execute('UPDATE gear SET deleted_at=?,retired_on=?,revision=revision+1 WHERE user_id=? AND id=?',
                             (now.isoformat(), retired_on or now.date().isoformat(), uid, gid))
            else:
                row = conn.execute('SELECT deleted_at FROM gear WHERE user_id=? AND id=?', (uid, gid)).fetchone()
                if row is None:
                    return None
                if row['deleted_at'] is not None:
                    return False
                now = datetime.now(timezone.utc)
                conn.execute('UPDATE gear SET deleted_at=?,retired_on=? WHERE user_id=? AND id=?',
                             (now.isoformat(), retired_on or now.date().isoformat(), uid, gid))
            conn.execute('DELETE FROM gear_default WHERE user_id=? AND gear_id=?', (uid, gid))
        return True

    def gear_rows(self, uid, include_retired=False):
        with self.conn() as conn:
            sql = 'SELECT * FROM gear WHERE user_id=?' + ('' if include_retired else ' AND deleted_at IS NULL') + ' ORDER BY id'
            return [self._gear_with_stats(conn, uid, dict(r)) for r in conn.execute(sql, (uid,))]

    def gear(self, uid, gid):
        """本人详情（含已退役，供审计）；非本人/不存在 → None。"""
        with self.conn() as conn:
            row = conn.execute('SELECT * FROM gear WHERE user_id=? AND id=?', (uid, gid)).fetchone()
            if row is None:
                return None
            gear = self._gear_with_stats(conn, uid, dict(row))
            gear['activities'] = [dict(r) for r in conn.execute("""
                SELECT a.id,a.start_time,a.distance_m,a.duration_s,a.source,a.deleted_at,ga.linked_at
                FROM gear_activity ga JOIN activities a ON a.user_id=ga.user_id AND a.id=ga.activity_id
                WHERE ga.user_id=? AND ga.gear_id=? AND a.deleted_at IS NULL ORDER BY a.start_time DESC,a.id DESC""", (uid, gid))]
        return gear

    def _gear_with_stats(self, conn, uid, gear):
        # 总里程＝未删除关联活动的距离求和（读时重算，不用永增计数）；缺距离不计入且标注。
        stats = conn.execute("""SELECT COUNT(*) AS n, SUM(a.distance_m) AS total_m, SUM(a.distance_m IS NULL) AS missing
            FROM gear_activity ga JOIN activities a ON a.user_id=ga.user_id AND a.id=ga.activity_id
            WHERE ga.user_id=? AND ga.gear_id=? AND a.deleted_at IS NULL""", (uid, gear['id'])).fetchone()
        total_km = rounded((stats['total_m'] or 0) / 1000, 2)
        threshold = gear['max_distance_km']
        gear['activity_count'] = stats['n']
        gear['missing_distance_count'] = stats['missing'] or 0
        gear['total_distance_km'] = total_km
        gear['threshold_reached'] = bool(threshold is not None and total_km >= threshold)
        gear['evidence'] = dict(label='已导入活动内合计', unit='km', status='未核验',
                                scope='本人全部未删除关联活动（手工与设备导入），缺距离活动不计入',
                                window='全部历史（无时间窗截断）')
        return self._gear_public(gear)

    def link_gear(self, uid, aid, gid):
        """每活动至多一双鞋：upsert 覆盖旧关联；活动/鞋任一非本人或已删 → None（404，不泄露存在性）。"""
        with self.conn() as conn:
            if conn.execute('SELECT 1 FROM activities WHERE user_id=? AND id=? AND deleted_at IS NULL', (uid, aid)).fetchone() is None:
                return None
            if conn.execute('SELECT 1 FROM gear WHERE user_id=? AND id=? AND deleted_at IS NULL', (uid, gid)).fetchone() is None:
                return None
            now = datetime.now(timezone.utc).isoformat()
            conn.execute("""INSERT INTO gear_activity (user_id,activity_id,gear_id,linked_at) VALUES (?,?,?,?)
                ON CONFLICT(user_id,activity_id) DO UPDATE SET gear_id=excluded.gear_id,linked_at=excluded.linked_at""",
                         (uid, aid, gid, now))
            row = conn.execute('SELECT * FROM gear_activity WHERE user_id=? AND activity_id=?', (uid, aid)).fetchone()
        return dict(row)

    def unlink_gear(self, uid, aid):
        with self.conn() as conn:
            if conn.execute('SELECT 1 FROM activities WHERE user_id=? AND id=?', (uid, aid)).fetchone() is None:
                return None
            cur = conn.execute('DELETE FROM gear_activity WHERE user_id=? AND activity_id=?', (uid, aid))
        return cur.rowcount > 0

    def activity_gear(self, uid, aid):
        with self.conn() as conn:
            if conn.execute('SELECT 1 FROM activities WHERE user_id=? AND id=? AND deleted_at IS NULL', (uid, aid)).fetchone() is None:
                return None
            row = conn.execute("""SELECT ga.*,g.name,g.brand_model,g.deleted_at AS gear_deleted
                FROM gear_activity ga JOIN gear g ON g.user_id=ga.user_id AND g.id=ga.gear_id
                WHERE ga.user_id=? AND ga.activity_id=?""", (uid, aid)).fetchone()
        return dict(row) if row else {}

    def set_default_gear(self, uid, gid):
        with self.conn() as conn:
            if conn.execute('SELECT 1 FROM gear WHERE user_id=? AND id=? AND deleted_at IS NULL', (uid, gid)).fetchone() is None:
                return None
            conn.execute('INSERT INTO gear_default (user_id,gear_id) VALUES (?,?) ON CONFLICT(user_id) DO UPDATE SET gear_id=excluded.gear_id', (uid, gid))
        return gid

    def default_gear(self, uid):
        with self.conn() as conn:
            row = conn.execute('SELECT gear_id FROM gear_default WHERE user_id=?', (uid,)).fetchone()
        return row['gear_id'] if row else None

    def clear_default_gear(self, uid):
        with self.conn() as conn:
            conn.execute('DELETE FROM gear_default WHERE user_id=?', (uid,))
        return True

    # ---- 训练日志 journal：按日期一条、revision 留版本、私密备注仅本人详情可见 ----

    def _merge_enabled(self, gear=False, activity=False):
        """旗标读取点（模块级变量由 running.register_running 从 env/config 同步）。
        关＝旧行为逐字节零变化：不比 revision、不写 field_stamps_json。
        C.2：gear 与 journal 各自独立旗标，合并/时间戳机制共用同一批 helper。
        C.3：activities 同模式接入（第三张表、第三个独立旗标），仍是同一批 helper。"""
        if activity:
            return bool(ACTIVITY_FIELD_MERGE_ENABLED)
        return bool(GEAR_FIELD_MERGE_ENABLED if gear else JOURNAL_FIELD_MERGE_ENABLED)

    def _row_stamps(self, row, fields):
        """通用「各字段最近更新时间戳」读取（journal/gear/activities 共用）：返回 (时间戳 dict, 来源标记)。
        列值为 NULL/坏 JSON（历史行、或旗标开启前写入的行）时，按行级时间戳等价推导并标 'row'——
        诚实声明这是近似值，不谎称字段级精确时间戳。行级时间戳的取列口径按表退化：
        updated_at → created_at → imported_at（activities 只有 imported_at，它是该行的入库时刻；
        gear 无 updated_at 列，退化为 created_at）。三张表互不重叠，journal/gear 取值逐值不变。"""
        raw = row['field_stamps_json'] if 'field_stamps_json' in row.keys() else None
        stamps = {}
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                stamps = {f: parsed.get(f) for f in fields if isinstance(parsed.get(f), str)}
        if len(stamps) == len(fields):
            return stamps, 'field'
        keys = row.keys()
        fallback = next((row[c] for c in ('updated_at', 'created_at', 'imported_at')
                         if c in keys and row[c]), None)
        return {f: fallback for f in fields}, 'row'

    def _journal_stamps(self, row):
        return self._row_stamps(row, JOURNAL_EDITABLE_FIELDS)

    def _conflict_payload(self, row, fields=None, extra_fields=()):
        """409 响应内容（journal/gear/activities 共用）：服务器当前行全字段值 + 各字段更新时间戳 +
        当前 revision + 删除/退役墓碑。private_notes 走本人详情口径（解密后回传），绝不回吐
        密文；activities.notes 本就是明文自填备注（无加密列），同样只在 owner 自己的写路径上出现；
        密文/内部列不外泄的契约由字段集合保证（activities 的可合并字段里没有加密字段）。
        owner 隔离由外层 WHERE user_id 保证。extra_fields 只进 fields 呈现（如 gear 的
        retired_on 墓碑字段），不参与字段级时间戳与合并判定。"""
        fields = JOURNAL_EDITABLE_FIELDS if fields is None else tuple(fields)
        stamps, source = self._row_stamps(row, fields)
        values = {key: row[key] for key in fields}
        if 'private_notes' in values:
            values['private_notes'] = self._decrypt_if_needed(values['private_notes'])
        for key in extra_fields:
            values[key] = row[key]
        return {'revision': row['revision'],
                'fields': values,
                'field_updated_at': stamps,
                'stamp_source': source,
                'deleted_at': row['deleted_at']}

    @staticmethod
    def _journal_public(row):
        """对外行投影：剥离内部列 field_stamps_json（时间戳只在 409 冲突体里回传，
        常规读路径响应键集与旧版逐字节一致）。"""
        data = dict(row)
        data.pop('field_stamps_json', None)
        return data

    def _gear_public(self, data):
        """gear 对外行投影（C.2）：field_stamps_json 恒剥离；revision 是本切片新增列，
        关态必须与基线响应键集逐字节一致 → 仅旗标开时暴露（新客户端据此发起乐观锁）。"""
        data.pop('field_stamps_json', None)
        if not self._merge_enabled(gear=True):
            data.pop('revision', None)
        return data

    def add_journal(self, uid, payload):
        entry_date = _check_date(payload.get('entry_date'), '日期')
        body = _check_journal_text(payload.get('body'), '训练记录', MAX_JOURNAL_BODY, required=True)
        private_notes = _check_journal_text(payload.get('private_notes'), '私密备注', MAX_NOTES, required=False)
        private_notes = self._encrypt_if_enabled(private_notes)
        now = datetime.now(timezone.utc).isoformat()
        # 旗标开：新建即记录各字段时间戳（同一 now），供后续 409 字段级对账；旗标关：不写该列。
        stamps = json.dumps({f: now for f in JOURNAL_EDITABLE_FIELDS}, ensure_ascii=False) if self._merge_enabled() else None
        columns = 'user_id,entry_date,body,private_notes,created_at'
        values = [uid, entry_date, body, private_notes, now]
        if self._merge_enabled():
            columns += ',field_stamps_json'
            values.append(stamps)
        try:
            with self.conn() as conn:
                cur = conn.execute('INSERT INTO journal (%s) VALUES (%s)' % (columns, ','.join('?' * len(values))),
                                   values)
                row = conn.execute('SELECT * FROM journal WHERE user_id=? AND id=?', (uid, cur.lastrowid)).fetchone()
        except sqlite3.IntegrityError:
            raise JournalDateConflict('该日期已有日志；请先编辑或删除当日记录')
        row = self._journal_public(row)
        row['private_notes'] = self._decrypt_if_needed(row['private_notes'])
        return row

    def journal_list(self, uid, date_from=None, date_to=None, limit=200):
        """列表/聚合投影：SQL 层就不取 private_notes——分享/导出路径结构上拿不到私密备注。"""
        if date_from is not None:
            date_from = _check_date(date_from, '起始日期')
        if date_to is not None:
            date_to = _check_date(date_to, '结束日期')
        sql = """SELECT id,entry_date,body,created_at,updated_at,revision,
                 (private_notes IS NOT NULL AND private_notes<>'') AS has_private_notes
                 FROM journal WHERE user_id=? AND deleted_at IS NULL"""
        params = [uid]
        if date_from is not None:
            sql += ' AND entry_date>=?'
            params.append(date_from)
        if date_to is not None:
            sql += ' AND entry_date<=?'
            params.append(date_to)
        sql += ' ORDER BY entry_date DESC,id DESC LIMIT ?'
        params.append(limit)
        with self.conn() as conn:
            return [dict(r) for r in conn.execute(sql, params)]

    def journal(self, uid, jid):
        """本人详情：唯一返回 private_notes 的读路径。加密开启时自动解密。"""
        with self.conn() as conn:
            row = conn.execute('SELECT * FROM journal WHERE user_id=? AND id=? AND deleted_at IS NULL', (uid, jid)).fetchone()
        if row is None:
            return None
        row = self._journal_public(row)
        row['private_notes'] = self._decrypt_if_needed(row['private_notes'])
        return row

    def update_journal(self, uid, jid, payload, base_revision=None):
        if not any(key in payload for key in ('entry_date', 'body', 'private_notes')):
            raise ValueError('没有可更正的字段')
        with self.conn() as conn:
            row = conn.execute('SELECT * FROM journal WHERE user_id=? AND id=? AND deleted_at IS NULL', (uid, jid)).fetchone()
            if row is None:
                return None
            # 乐观锁（仅旗标开、且客户端带 base_revision 时启用）：同事务内比对行版本，
            # 不一致 → 409 且绝不写入（含不产生 journal_revisions 快照）。不带 base_revision
            # 的旧客户端在此处直接落到原路径，行为零变化。
            merge = self._merge_enabled()
            if merge and base_revision is not None and int(base_revision) != row['revision']:
                raise JournalRevisionConflict(self._conflict_payload(row))
            current = {key: row[key] for key in ('entry_date', 'body', 'private_notes')}
            # 变更判定必须用明文两侧：加密开启后同明文两次加密密文不同（Fernet 随机 IV），
            # 比密文会把「未改的字段」误判为已改；比密文与新明文则会把「已改的字段」误判为未改。
            old_plain = {'entry_date': row['entry_date'], 'body': row['body'],
                         'private_notes': self._decrypt_if_needed(row['private_notes'])}
            new_plain = dict(old_plain)
            if 'entry_date' in payload:
                new_plain['entry_date'] = current['entry_date'] = _check_date(payload['entry_date'], '日期')
            if 'body' in payload:
                new_plain['body'] = current['body'] = _check_journal_text(
                    payload['body'], '训练记录', MAX_JOURNAL_BODY, required=True)
            if 'private_notes' in payload:
                new_plain['private_notes'] = _check_journal_text(
                    payload['private_notes'], '私密备注', MAX_NOTES, required=False)
                current['private_notes'] = self._encrypt_if_enabled(new_plain['private_notes'])
            prior = {key: row[key] for key in ('entry_date', 'body', 'private_notes', 'revision')}
            # 快照契约：旗标开启时 prior_json 内的私密备注也必须是密文。历史明文行在
            # 旗标开启后的首次更正会被补加密后写入快照，避免「活行已加密、快照仍留明文」。
            prior['private_notes'] = self._encrypt_snapshot(prior['private_notes'])
            now = datetime.now(timezone.utc).isoformat()
            sets = 'entry_date=?,body=?,private_notes=?,updated_at=?,revision=revision+1'
            params = [current['entry_date'], current['body'], current['private_notes'], now]
            if merge:
                # 字段级时间戳：值真的变了才刷新，未变的字段保留原时间戳（合并时才能判较新编辑者）。
                previous, _ = self._journal_stamps(row)
                stamps = {key: (now if new_plain[key] != old_plain[key] else previous[key])
                          for key in JOURNAL_EDITABLE_FIELDS}
                sets += ',field_stamps_json=?'
                params.append(json.dumps(stamps, ensure_ascii=False))
            try:
                conn.execute('INSERT INTO journal_revisions (journal_id,user_id,changed_at,prior_json) VALUES (?,?,?,?)',
                             (jid, uid, now, json.dumps(prior, ensure_ascii=False)))
                conn.execute('UPDATE journal SET %s WHERE user_id=? AND id=?' % sets,
                             params + [uid, jid])
            except sqlite3.IntegrityError:
                raise JournalDateConflict('目标日期已有日志；请先编辑或删除当日记录')
            updated = conn.execute('SELECT * FROM journal WHERE user_id=? AND id=?', (uid, jid)).fetchone()
        updated = self._journal_public(updated)
        updated['private_notes'] = self._decrypt_if_needed(updated['private_notes'])
        return updated

    def delete_journal(self, uid, jid, base_revision=None):
        with self.conn() as conn:
            if self._merge_enabled():
                row = conn.execute('SELECT * FROM journal WHERE user_id=? AND id=?', (uid, jid)).fetchone()
                if row is None:
                    return None
                if row['deleted_at'] is not None:
                    return False
                # 删除同样受乐观锁保护：别的端已改过 → 409 回传当前状态，由人确认后再删
                # （破坏性操作不自动合并、不自动重试）。
                if base_revision is not None and int(base_revision) != row['revision']:
                    raise JournalRevisionConflict(self._conflict_payload(row))
            else:
                row = conn.execute('SELECT deleted_at FROM journal WHERE user_id=? AND id=?', (uid, jid)).fetchone()
                if row is None:
                    return None
                if row['deleted_at'] is not None:
                    return False
            conn.execute('UPDATE journal SET deleted_at=? WHERE user_id=? AND id=?',
                         (datetime.now(timezone.utc).isoformat(), uid, jid))
        return True

    def journal_revisions(self, uid, jid):
        with self.conn() as conn:
            if conn.execute('SELECT 1 FROM journal WHERE user_id=? AND id=?', (uid, jid)).fetchone() is None:
                return None
            rows = [dict(r) for r in conn.execute(
                'SELECT id,journal_id,changed_at,prior_json FROM journal_revisions WHERE user_id=? AND journal_id=? ORDER BY id', (uid, jid))]
        # 本人读路径：快照里的私密备注解密回明文（旗标关或历史明文原样通过）。
        # 解密失败沿用 fail-closed，由调用方得到明确错误，绝不回吐密文。
        for row in rows:
            raw = row.get('prior_json')
            if not isinstance(raw, str):
                continue
            try:
                prior = json.loads(raw)
            except ValueError:
                continue  # 非 JSON 历史值不猜测，原样返回
            if isinstance(prior, dict) and isinstance(prior.get('private_notes'), str):
                prior['private_notes'] = self._decrypt_if_needed(prior['private_notes'])
                row['prior_json'] = json.dumps(prior, ensure_ascii=False)
        return rows

    # ---- 补给/饮水卡本人偏好 nutrition_pref（P3 缺口批切片⑨）：仅本人、单行 upsert ----

    def nutrition_pref(self, uid):
        """读本人偏好；未设置返回默认值（不建库行）。"""
        from running.nutrition import default_pref
        with self.conn() as conn:
            row = conn.execute('SELECT * FROM nutrition_pref WHERE user_id=?', (uid,)).fetchone()
        if row is None:
            return dict(default_pref(), updated_at=None)
        return {'allergens_exclude': json.loads(row['allergens_exclude'] or '[]'),
                'diet_pattern': row['diet_pattern'], 'climate_hint': row['climate_hint'],
                'updated_at': row['updated_at']}

    def set_nutrition_pref(self, uid, allergens_exclude, diet_pattern, climate_hint):
        """upsert 本人偏好（校验在路由层完成）；单行覆盖，updated_at 刷新。"""
        now = datetime.now(timezone.utc).isoformat()
        payload = json.dumps(sorted(set(allergens_exclude)), ensure_ascii=False)
        with self.conn() as conn:
            conn.execute('INSERT INTO nutrition_pref (user_id,allergens_exclude,diet_pattern,climate_hint,updated_at) '
                         'VALUES (?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET '
                         'allergens_exclude=excluded.allergens_exclude, diet_pattern=excluded.diet_pattern, '
                         'climate_hint=excluded.climate_hint, updated_at=excluded.updated_at',
                         (uid, payload, diet_pattern, climate_hint, now))
        return self.nutrition_pref(uid)

    # ---- 建议采纳/忽略 advice_ack（r42c）：仅本人、复合主键 upsert 覆盖、cleared＝删除 ----
    # 表随 schema v19 无条件建立；本组方法只在 TRAINING_ADVICE_ACK_ENABLED 开时被路由调用。

    def advice_ack_states(self, uid):
        """本人全部采纳状态：{advice_id: state}；无记录返回空 dict（读不建行）。"""
        with self.conn() as conn:
            return {row['advice_id']: row['state'] for row in conn.execute(
                'SELECT advice_id, state FROM advice_ack WHERE user_id=?', (uid,))}

    def set_advice_ack(self, uid, advice_id, state):
        """adopted/dismissed 置态（同键 upsert 覆盖，updated_at 刷新）。校验在路由层。"""
        now = datetime.now(timezone.utc).isoformat()
        with self.conn() as conn:
            conn.execute('INSERT INTO advice_ack (user_id, advice_id, state, updated_at) '
                         'VALUES (?,?,?,?) ON CONFLICT(user_id, advice_id) DO UPDATE SET '
                         'state=excluded.state, updated_at=excluded.updated_at',
                         (uid, advice_id, state, now))
        return {'advice_id': advice_id, 'state': state, 'updated_at': now}

    def clear_advice_ack(self, uid, advice_id):
        """撤销（cleared）：删除本人该条建议的状态行；无行时 removed=False（幂等）。"""
        with self.conn() as conn:
            cur = conn.execute('DELETE FROM advice_ack WHERE user_id=? AND advice_id=?',
                               (uid, advice_id))
        return cur.rowcount > 0


def public_journal(row):
    """分享/导出专用投影：剥离私密备注。任何非本人详情路径必须经此函数。
    内部实现列（field_stamps_json）同样绝不外泄。"""
    return {key: value for key, value in dict(row).items()
            if key not in ('private_notes', 'field_stamps_json')}


def _check_date(value, label):
    from datetime import date
    try:
        return date.fromisoformat(str(value or '')).isoformat()
    except ValueError:
        raise ValueError('%s须为 YYYY-MM-DD 格式' % label)


def _check_journal_text(value, label, limit, required):
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ValueError('%s必填' % label)
        return None
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError('%s不能超过 %d 字' % (label, limit))
    return value


def _gear_fields(payload, creating):
    name = payload.get('name')
    if creating or 'name' in payload:
        if not isinstance(name, str) or not name.strip():
            raise ValueError('跑鞋名称必填')
        if len(name) > MAX_GEAR_NAME:
            raise ValueError('跑鞋名称不能超过 %d 字' % MAX_GEAR_NAME)
    fields = {'name': name.strip() if isinstance(name, str) else name}
    brand = payload.get('brand_model')
    if brand is not None and (not isinstance(brand, str) or len(brand) > MAX_GEAR_NAME):
        raise ValueError('品牌型号不能超过 %d 字' % MAX_GEAR_NAME)
    fields['brand_model'] = brand if isinstance(brand, str) and brand.strip() else None
    fields['started_on'] = _check_date(payload.get('started_on'), '启用日期') if payload.get('started_on') else None
    _check_notes(payload.get('notes'))
    fields['notes'] = payload.get('notes') if isinstance(payload.get('notes'), str) else None
    threshold = payload.get('max_distance_km')
    fields['max_distance_km'] = float(threshold) if finite(threshold) and threshold > 0 else None
    return fields
