"""佳明 API FIT 下载＋导入（切片A；旗标 GARMIN_API_FIT_ENABLED，默认关＝零行为变化）。AGPL-3.0

契约（端点待真实 key 实测，参照实现 indaco/garmin-personal-mcp）：
- 下载：GET /download-service/files/activity/{id}（client.download_activity_fit）；
  参照实现返回 zip 包裹的 FIT，本模块内存解包（裸 FIT 或恰含一个 .fit 的 zip 都兼容；
  条目名防御＋单 FIT ≤10 MiB，绝不落盘）；
- 导入：复用既有管线——fit_import.parse_fit（单 session/合法 CRC/≤10 MiB/sub_sport→subtype
  显式映射）＋store.add（去重 UNIQUE(user_id,file_sha256)/garmin_activity_id）＋best-effort
  save_track/save_metrics（与 ZIP 导入同一组旗标）；
- P1 规则：存 UTC 摘要＋SHA-256＋track/metrics，不保存 GPS 原文件（字节只在内存）；
- 成功行 source 标 'garmin_api'（新枚举值；既有 source 语义不变）；
- 预算/冷却：与 perform_sync 同一 per-user 账本（每次 HTTP 尝试计 1，冷却 300s 共享）；
- demo 模式不支持 FIT 下载（demo 客户端无下载面）。
"""
import io
import zipfile
from datetime import date

from .fit_import import MAX_FIT_BYTES
from .garmin_client import GarminError, clean_activity_id
from .garmin_sync import (
    BudgetMeter, COOLDOWN_SECONDS, SYNC_ERROR_SUMMARY, _parse, _upsert_sync_state,
    make_client, utcnow,
    SyncBudgetExhausted, SyncConnectionExpired, SyncCoolingDown, SyncFailure, SyncNotConnected,
)
from .garmin_zip_import import _fit_precheck
from .track_import import parse_upload
from .track_map import extract_track_points, simplify_track, build_metric_samples

UNWRAP_ERROR = '佳明 FIT 下载结构未核验；响应内容已隐藏'
PARSE_ERROR = '无法解析 FIT：请检查格式、CRC 和单 session 活动摘要'


def unwrap_garmin_fit(raw):
    """参照实现返回 zip 包裹的 FIT；本模块兼容裸 FIT 与 zip 包裹 FIT。
    zip 安全：仅内存（不落盘）、条目名防御（绝对路径/盘符/..）、恰一个 .fit 条目、
    单 FIT ≤10 MiB；结构异常 → ValueError（脱敏，不回显原始字节）。"""
    if not raw or raw[:2] != b'PK':
        return raw
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise ValueError(UNWRAP_ERROR) from None
    fits = []
    fit_bytes = None
    with zf:
        for info in zf.infolist():
            name = info.filename
            if name.startswith('/') or name.startswith('\\'):
                raise ValueError(UNWRAP_ERROR)
            for part in name.replace('\\', '/').split('/'):
                if part == '..':
                    raise ValueError(UNWRAP_ERROR)
            if info.is_dir() or not name.lower().endswith('.fit'):
                continue
            fits.append(info)
            if len(fits) > 1:
                break
        if len(fits) == 1 and fits[0].file_size <= MAX_FIT_BYTES:
            fit_bytes = zf.read(fits[0])
    if fit_bytes is None:
        raise ValueError(UNWRAP_ERROR)
    return fit_bytes


def import_api_fit(uid, raw, store, flags, garmin_activity_id, enrich=False):
    """下载字节 → 既有管线：解包 → 预检 → parse_upload → store.add 去重 →
    best-effort 轨迹/指标。返回 (status, reason)：imported/duplicate/enriched/skipped/failed＋脱敏原因。
    flags: {'track','facets','zones'} 持久化开关（沿用 TRACK_MAP/FACET_CHARTS/ZONES 旗标）。
    enrich=True（自动同步补导入/手动下载命中既有行）：去重命中时补全该行
    （subtype 仅当 NULL、laps/track/metrics 仅当缺失，绝不覆盖已有值）→ 'enriched'。"""
    try:
        fit_bytes = unwrap_garmin_fit(raw)
    except ValueError:
        return ('failed', PARSE_ERROR)
    pre = _fit_precheck(fit_bytes)
    if pre is not None:
        return pre
    name = 'garmin-%s.fit' % str(garmin_activity_id)
    try:
        activity, laps = parse_upload(name, fit_bytes)
    except ValueError:
        return ('failed', PARSE_ERROR)
    activity['source'] = 'garmin_api'
    activity['garmin_activity_id'] = str(garmin_activity_id)
    try:
        row, created = store.add(uid, activity, laps)
    except ValueError as exc:
        return ('failed', str(exc))
    track_points = None
    metric_samples = None
    if flags.get('track') or flags.get('facets') or flags.get('zones'):
        # additive best-effort：仅新导入/补全存抽稀轨迹/指标序列；原始字节不落盘；失败不影响摘要。
        try:
            raw_points = extract_track_points(name, fit_bytes)
            if flags.get('track'):
                track_points = simplify_track(raw_points)
            if flags.get('facets') or flags.get('zones'):
                metric_samples = build_metric_samples(raw_points)
        except ValueError:
            pass
    if created:
        if flags.get('track') and track_points and len(track_points) >= 2:
            store.save_track(uid, row['id'], track_points)
        if (flags.get('facets') or flags.get('zones')) and metric_samples and len(metric_samples) >= 2:
            store.save_metrics(uid, row['id'], metric_samples)
        return ('imported', None)
    if enrich:
        n = store.enrich_activity(uid, row['id'], subtype=activity.get('subtype'), laps=laps,
                                  track_points=track_points, metric_samples=metric_samples,
                                  garmin_activity_id=garmin_activity_id)
        if n:
            return ('enriched', None)
    return ('duplicate', None)


def perform_fit_download(app, store, uid, vault, activity_id, enforce=True, now=None, flags=None):
    """手动 FIT 下载＋导入：与 perform_sync 共用冷却与日预算账本（本端点仅在旗标开时存在，
    enforce 恒 True＝新行为，不改既有同步行为）。
    返回 {'status','reason'}；抛 SyncNotConnected/SyncConnectionExpired/SyncCoolingDown/
    SyncBudgetExhausted/SyncFailure；demo 模式 → ValueError（路由映射 400）。
    下载失败（含 401/403 标记连接 invalid）→ SyncFailure；导入失败 → status='failed'（200/400 由路由定）。"""
    now = now or utcnow()
    flags = flags or {}
    aid = clean_activity_id(activity_id)
    with store.conn() as conn:
        row = conn.execute('SELECT * FROM garmin_connection WHERE user_id=?', (uid,)).fetchone()
    row = dict(row) if row else None
    if not row:
        raise SyncNotConnected()
    if row['mode'] == 'demo':
        raise ValueError('演示模式不支持 FIT 下载')
    if date.fromisoformat(row['key_expiry']) <= date.today():
        raise SyncConnectionExpired()
    meter = None
    if enforce:
        with store.conn() as conn:
            st = conn.execute('SELECT last_run_at FROM sync_state WHERE user_id=?', (uid,)).fetchone()
        if st and st['last_run_at']:
            if (now - _parse(st['last_run_at'])).total_seconds() < COOLDOWN_SECONDS:
                raise SyncCoolingDown()
        meter = BudgetMeter(store, uid, now=lambda: now)
    try:
        api = make_client(app, row, vault, count_call=meter.consume if meter else None)
        raw = api.download_activity_fit(aid)
    except (GarminError, ValueError, KeyError, TypeError, AttributeError) as exc:
        # SyncBudgetExhausted 不在此捕获集内，直接上抛给调用方（429）。
        with store.conn() as conn:
            if isinstance(exc, GarminError) and exc.status in (401, 403):
                conn.execute("UPDATE garmin_connection SET status='invalid' WHERE user_id=?", (uid,))
        _upsert_sync_state(store, uid, now.isoformat(), 'error', SYNC_ERROR_SUMMARY)
        raise SyncFailure(SYNC_ERROR_SUMMARY) from None
    result = import_api_fit(uid, raw, store, flags, garmin_activity_id=aid, enrich=True)
    _upsert_sync_state(store, uid, now.isoformat(), 'ok', None)
    return {'status': result[0], 'reason': result[1]}
