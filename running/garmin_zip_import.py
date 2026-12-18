"""佳明数据导出 ZIP 全量导入（含 GPS，P3 缺口批切片⑩）。AGPL-3.0

旗标 GARMIN_ZIP_IMPORT_ENABLED（默认关＝零行为变化）。复用既有导入管线，不另造解析器：
- 摘要＋圈速：track_import.parse_upload（FIT 走 fit_import.parse_fit，单 session、≤10MB、CRC）；
- GPS 轨迹：track_map.extract_track_points → simplify_track → store.save_track；
- 指标序列：build_metric_samples → store.save_metrics；
- 入库去重：store.add（UNIQUE(user_id,file_sha256)/garmin_activity_id），created=False 即重复。
每个成功导入的活动全量落库：摘要＋laps＋GPS 轨迹＋指标序列（原始 FIT 字节不落盘）。

真实佳明导出结构：活动 FIT 不在外层，而在嵌套 zip
DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_*_Part*.zip（大账号分多 Part），
外层另含 DI-Connect-Fitness/Metrics/Device 等文件夹（本切片只取活动 FIT，其余跳过）。
解析器递归内存遍历：外层→任意嵌套 .zip→按扩展名取 .fit（不硬编码单一路径，兼容文件夹变体）。

ZIP 安全（内存零拷贝）：zipfile.ZipFile(io.BytesIO(raw)) 逐条 read() 进内存，
绝不解压落盘（防 zip-slip，不向外拷贝字节）；嵌套 zip 同样在内存中打开。
- zip 炸弹防护：外层＋各嵌套层条目总数、未压缩总字节、单 FIT ≤ MAX_FIT_BYTES(10MB)、
  嵌套深度 ≤ MAX_NESTING_DEPTH；超限拒绝（GarminZipError）；
- 条目名防御：拒绝绝对路径/盘符/..（含反斜杠变体）；
- 跳过目录、__MACOSX/、.@__thumb、非 .fit；加密 ZIP → 明确报错；
- 上传总大小上限 GARMIN_ZIP_MAX_BYTES（默认 200MB，须容纳真实样本：外层 35MB/内层 87MB）。

后台导入任务（万级文件同步会超时）：garmin_import_jobs 表＋后台线程。
POST 建 job 返回 202+job_id（服务端随机 id）；GET 查进度（owner 隔离，仅本人 uid）；
后台线程异常捕获写 job.error（脱敏），不崩溃进程；同 uid 进行中任务重复提交 → 409 拒绝。
错误脱敏：解析异常不回显原始字节/堆栈（from None）；逐文件失败只报名字＋归类原因。
"""
import io
import json
import re
import threading
import zipfile

from .fit_import import MAX_FIT_BYTES
from .track_import import parse_upload
from .track_map import extract_track_points, simplify_track, build_metric_samples

DEFAULT_GARMIN_ZIP_MAX_BYTES = 200 * 1024 * 1024
MAX_NESTING_DEPTH = 3            # 外层=1 层；再嵌套两层为上限，更深拒绝
MAX_TOTAL_ENTRIES = 20000        # 外层＋全部嵌套层条目总数（真实样本：外层 149＋内层 10894）
MAX_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
MAX_FAILURE_DETAILS = 50         # job 失败明细上限（防 job 表无界增长）
JOB_UPDATE_EVERY = 25            # 每处理 N 个文件更新一次 job 计数（万级文件进度可见）


class GarminZipError(ValueError):
    """ZIP 安全/结构校验失败（脱敏文案，不回显原始字节）。"""


def _check_entry_name(name):
    """条目名防御：拒绝绝对路径/盘符/..（含反斜杠变体）。"""
    if name.startswith('/') or name.startswith('\\'):
        raise GarminZipError('ZIP 条目名含绝对路径，已拒绝')
    if len(name) >= 2 and name[1] == ':' and name[0].isascii() and name[0].isalpha():
        raise GarminZipError('ZIP 条目名含盘符，已拒绝')
    for part in name.replace('\\', '/').split('/'):
        if part == '..':
            raise GarminZipError('ZIP 条目名含 ..，已拒绝')


def _iter_zip_layer(zf, depth, limits, fits_out, skipped_out, stats, path_prefix=''):
    """内存遍历单层 zip：校验条目名；跳过目录/__MACOSX/.@__thumb/非 fit；
    嵌套 .zip 内存递归（深度上限）；.fit 收集（read_fit 时读字节）。
    产出名带完整路径（外层/内层…），多 Part 同名文件不冲突、失败明细可定位。
    stats 跨层累计条目/未压缩字节，超限抛 GarminZipError。"""
    for info in zf.infolist():
        stats['entries'] += 1
        if stats['entries'] > limits['max_entries']:
            raise GarminZipError('ZIP 条目总数超出上限，已拒绝（zip 炸弹防护）')
        name = info.filename
        _check_entry_name(name)
        lower = name.lower()
        parts = lower.split('/')
        if info.is_dir() or lower.startswith('__macosx/') or '/__macosx/' in lower:
            continue
        if any(p.startswith('.@__thumb') for p in parts):
            continue
        if info.flag_bits & 0x1:
            raise GarminZipError('不支持加密 ZIP，请导出未加密文件')
        if info.file_size > limits['max_uncompressed']:
            raise GarminZipError('ZIP 未压缩总量超出上限，已拒绝（zip 炸弹防护）')
        stats['uncompressed'] += info.file_size
        if stats['uncompressed'] > limits['max_uncompressed']:
            raise GarminZipError('ZIP 未压缩总量超出上限，已拒绝（zip 炸弹防护）')
        full_name = path_prefix + name
        if lower.endswith('.zip'):
            if depth + 1 > limits['max_depth']:
                raise GarminZipError('ZIP 嵌套深度超出上限，已拒绝')
            inner_raw = zf.read(info)          # 内存读取，绝不落盘
            try:
                inner = zipfile.ZipFile(io.BytesIO(inner_raw))
            except zipfile.BadZipFile:
                skipped_out.append((full_name, '嵌套 ZIP 无法读取，已跳过'))
                continue
            with inner:
                _iter_zip_layer(inner, depth + 1, limits, fits_out, skipped_out, stats,
                                path_prefix=full_name + '/')
        elif lower.endswith('.fit'):
            if info.file_size > MAX_FIT_BYTES:
                raise GarminZipError('单个 FIT 超过 10 MB，已拒绝')
            fits_out.append((full_name, zf.read(info) if limits['read_fit'] else None))


def scan_garmin_zip(raw, max_bytes=DEFAULT_GARMIN_ZIP_MAX_BYTES, read_fit=True,
                    max_entries=MAX_TOTAL_ENTRIES, max_uncompressed=MAX_UNCOMPRESSED_BYTES,
                    max_depth=MAX_NESTING_DEPTH):
    """内存遍历佳明导出 ZIP（外层＋全部嵌套层），产出 (fits, skipped)。

    fits: [(name, fit_bytes|None)]（read_fit=False 预检模式为 None 占位，不读 FIT 字节）；
    skipped: [(name, 脱敏原因)]（无法读取的嵌套 zip 等，诚实归类不静默）。
    安全校验失败抛 GarminZipError（脱敏）：超总大小/非 ZIP/zip-slip/加密/
    超条目/超未压缩总量/超单 FIT/超嵌套深度。全程内存零拷贝，绝不落盘。
    """
    if not raw:
        raise GarminZipError('ZIP 文件为空')
    if len(raw) > max_bytes:
        raise GarminZipError('ZIP 超过大小上限，已拒绝')
    try:
        outer = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise GarminZipError('不是有效的 ZIP 文件') from None
    limits = {'max_entries': max_entries, 'max_uncompressed': max_uncompressed,
              'max_depth': max_depth, 'read_fit': read_fit}
    fits_out, skipped_out = [], []
    stats = {'entries': 0, 'uncompressed': 0}
    with outer:
        _iter_zip_layer(outer, 1, limits, fits_out, skipped_out, stats)
    return fits_out, skipped_out


_SAFE_FIT_LINE = re.compile(
    r'Invalid \.FIT File Header|Irregular File Header Size|'
    r'Tried to read [0-9]{1,9} bytes from \.FIT file but got [0-9]{1,9}|'
    r'CRC Mismatch \[computed: 0x[0-9A-F]{4}, read: 0x[0-9A-F]{4}\]|'
    r'Got data message with invalid local message type [0-9]{1,3}|'
    r'No such dev_data_index=[0-9]{1,3} found')


def _fit_error_reason(exc):
    # 未知消息可能包含字节、路径或无前缀 token；仅放行已知的结构化诊断首行。
    reason = '无法解析 FIT：' + type(exc).__name__
    if exc.args and isinstance(exc.args[0], str):
        lines = exc.args[0][:128].splitlines()
        if lines and len(lines[0]) < 128 and _SAFE_FIT_LINE.fullmatch(lines[0]):
            return reason + ': ' + lines[0]
    return reason


def _fit_precheck(raw):
    """parse_upload 前预归类：返回 None＝单 session 活动 FIT 且含 start_time（可导入）；
    否则返回 (status, 脱敏原因)。结构解析失败→failed；无 session→skipped（非活动文件）；
    多 session→failed（parse_fit 规则，诚实拒绝）；缺 start_time→skipped（不臆造时间）。"""
    try:
        from fitparse import FitFile
        fit = FitFile(io.BytesIO(raw), check_crc=True)
        messages = list(fit.get_messages())
    except Exception as exc:
        return ('failed', _fit_error_reason(exc))
    sessions = [m for m in messages if m.name == 'session']
    if not sessions:
        return ('skipped', '非活动文件（无 session 记录）')
    if len(sessions) > 1:
        return ('failed', '多运动文件：P1 仅接受单 session 活动 FIT')
    values = sessions[0].get_values()
    if values.get('start_time') is None:
        return ('skipped', '活动缺少 start_time，未导入')
    return None


# ---------- r40：CRC 不符 FIT 的显式容错重导（FIT_CRC_TOLERANT_IMPORT_ENABLED，默认关） ----------
# A 节判据（证据 round-40/evidence/fit-a-experiment.json：基线 c65ed7f 上合成 7 类样本实测）：
#  1. 仅尾部 CRC 字节不符（消息体完整）：check_crc=False 读出与正常件逐字段相同的
#     session（start_time/total_distance/total_timer_time 一致）→ CRC 不符本身不证明数据缺失，
#     存在一条「可证明结构完好」的降级空间。
#  2. 结构截断（尾部截断、文件头截断、去 CRC trailer 的断尾）：check_crc=False 仍抛
#     FitEOFError/FitHeaderError，读不出 session → 截断件在容错路径依旧 fail-closed，
#     不存在「截断件伪装成完整 session 入库」的通道——这是允许开容错门的判据核心。
#  3. session 存在但距离/时长被腐蚀（如 distance=0 + duration=1800）：靠自洽门拦下。
# 结论：CRC 不符「可能」意味着文件截断，直接放行＝把残缺数据当真值，违反
# 「缺数＝缺失、不伪造」的口径纪律 → check_crc=True 的拒绝必须保持为默认路径；
# 容错只在用户显式开旗（env 值严格 '1'）后生效，且仅接受
# 「结构完好 ＋ 唯一 session ＋ start_time 非空 ＋ 距离/时长自洽」四关全过的 CRC 不符件，
# 入库行带可见标记；任一关不过 → 仍然拒绝并给结构化原因。禁静默降级、禁填零/插值。
CRC_TOLERANT_NOTE = 'CRC 校验失败导入（数据可能不完整）'
_CRC_SPEED_MIN = 0.1   # m/s：拦下距离/时长倒挂、零值腐蚀
_CRC_SPEED_MAX = 12.0  # m/s：优于世界纪录配速即视为数据损坏，不是跑步


def _is_crc_only_failure(reason):
    """严格预检的分类结果是否恰为「CRC 不符」——只有这类才进容错通道。
    精确匹配结构化串（CRC Mismatch）：EOF/header/多 session/通用兜底文案一律 False。"""
    return bool(reason) and 'CRC Mismatch' in reason


def _fit_tolerant_accept(raw):
    """容错重导预检（仅在旗标开且严格预检判为 CRC 不符后调用）。
    返回 None＝可容错接受（结构完好＋唯一 session＋start_time＋距离/时长自洽）；
    否则 (status, 脱敏原因)——结构仍坏的文件这里依旧 failed，绝不入库。"""
    try:
        from fitparse import FitFile
        fit = FitFile(io.BytesIO(raw), check_crc=False)
        messages = list(fit.get_messages())
    except Exception as exc:
        return ('failed', _fit_error_reason(exc))
    sessions = [m for m in messages if m.name == 'session']
    if not sessions:
        return ('skipped', '非活动文件（无 session 记录）')
    if len(sessions) > 1:
        return ('failed', '多运动文件：P1 仅接受单 session 活动 FIT')
    values = sessions[0].get_values()
    if values.get('start_time') is None:
        return ('skipped', '活动缺少 start_time，未导入')
    try:
        distance = float(values.get('total_distance'))
        duration = float(values.get('total_timer_time'))
    except (TypeError, ValueError):
        return ('failed', 'CRC 容错被拒：距离/时长缺失或非数值')
    if not (distance > 0 and duration > 0
            and _CRC_SPEED_MIN <= distance / duration <= _CRC_SPEED_MAX):
        return ('failed', 'CRC 容错被拒：距离/时长缺失或不自洽')
    return None


def import_one(uid, name, raw, store, flags, app=None):
    """单 FIT 全量导入（复用既有管线）：parse_upload → store.add 去重 →
    新活动 best-effort 持久化 GPS 轨迹/指标序列（失败不影响摘要）。
    返回 (status, reason)：imported/duplicate/skipped/failed＋脱敏原因（不回显原始字节）。
    flags: {'track','facets','zones'} 持久化开关（沿用 TRACK_MAP/FACET_CHARTS/ZONES 旗标）；
    r40 追加 'fit_crc_tolerant'（缺省即假：关态执行路径与基线逐字节相同）。"""
    pre = _fit_precheck(raw)
    tolerant = False
    if pre is not None:
        if pre[0] == 'failed' and flags.get('fit_crc_tolerant') \
                and _is_crc_only_failure(pre[1]):
            tolerant_pre = _fit_tolerant_accept(raw)
            if tolerant_pre is not None:
                return tolerant_pre
            tolerant = True
        else:
            return pre
    try:
        activity, laps = parse_upload(name, raw, crc_tolerant=tolerant)
    except ValueError:
        return ('failed', '无法解析 FIT：请检查格式、CRC 和单 session 活动摘要')
    if tolerant:
        # 可见状态（判据第 4 条）：不加 schema——notes 是既有列，标记为系统常量；
        # 设备来源记录只读（running_store.py:243/561 DeviceSourceError），
        # 该 notes 不会被用户更正路径改写，标记恒可信任。
        activity = dict(activity)
        activity['notes'] = CRC_TOLERANT_NOTE
    try:
        row, created = store.add(uid, activity, laps, app=app)
    except ValueError as exc:
        return ('failed', str(exc))
    if created and (flags.get('track') or flags.get('facets') or flags.get('zones')):
        # additive best-effort：仅新导入存抽稀轨迹/指标序列；原始字节不落盘；失败不影响摘要。
        # r40：容错件的 GPS 抽取仍走既有 fail-closed 路径——CRC 坏不保证轨迹完整，
        # 解不出来就保持「无轨迹」，绝不补点。
        try:
            raw_points = extract_track_points(name, raw)
            if flags.get('track'):
                points = simplify_track(raw_points)
                if len(points) >= 2:
                    store.save_track(uid, row['id'], points)
            if flags.get('facets') or flags.get('zones'):
                samples = build_metric_samples(raw_points)
                if len(samples) >= 2:
                    store.save_metrics(uid, row['id'], samples)
        except ValueError:
            pass
    return ('imported', None) if created else ('duplicate', None)


def run_import_job(store, uid, job_id, raw, flags, max_bytes=DEFAULT_GARMIN_ZIP_MAX_BYTES, app=None):
    """后台线程体：pending→running→done/failed。逐 FIT 全量入库、周期性更新 job 计数；
    任何异常写 job.error（脱敏 from None），不崩溃进程。"""
    try:
        store.update_garmin_job(job_id, status='running')
        fits, skipped = scan_garmin_zip(raw, max_bytes=max_bytes, read_fit=True)
        total = len(fits) + len(skipped)
        store.update_garmin_job(job_id, total=total)
        counts = {'imported': 0, 'duplicate': 0, 'skipped': 0, 'failed': 0}
        failures = []

        def note_failed(name, reason):
            if len(failures) < MAX_FAILURE_DETAILS:
                failures.append({'name': name, 'reason': reason})

        for name, reason in skipped:
            counts['skipped'] += 1
            note_failed(name, reason)
        for i, (name, fit_bytes) in enumerate(fits):
            status, reason = import_one(uid, name, fit_bytes, store, flags, app=app)
            counts[status] += 1
            if status == 'failed':
                note_failed(name, reason)
            if (i + 1) % JOB_UPDATE_EVERY == 0 or i + 1 == len(fits):
                store.update_garmin_job(job_id, processed=counts['imported'] + counts['duplicate']
                                        + counts['skipped'] + counts['failed'],
                                        imported=counts['imported'], duplicate=counts['duplicate'],
                                        skipped=counts['skipped'], failed=counts['failed'],
                                        failures_json=json.dumps(failures, ensure_ascii=False))
        store.finish_garmin_job(job_id, 'done',
                                imported=counts['imported'], duplicate=counts['duplicate'],
                                skipped=counts['skipped'], failed=counts['failed'],
                                failures_json=json.dumps(failures, ensure_ascii=False))
    except GarminZipError as exc:
        store.finish_garmin_job(job_id, 'failed', error=str(exc))
    except Exception:
        # 脱敏：不回显内部异常/堆栈/原始字节
        store.finish_garmin_job(job_id, 'failed', error='导入任务执行失败，请稍后重试')


def start_import_job(store, uid, raw, flags, max_bytes=DEFAULT_GARMIN_ZIP_MAX_BYTES):
    """建 job（pending）并启动后台线程；返回 job_id。job_id 服务端随机（uuid4 hex）。"""
    # 在线程边界前解引用；LocalProxy 不能跨线程传递。
    from flask import current_app, has_app_context
    app = current_app._get_current_object() if has_app_context() else None
    job_id = store.create_garmin_job(uid)
    t = threading.Thread(target=run_import_job,
                         args=(store, uid, job_id, raw, flags, max_bytes),
                         kwargs={'app': app},
                         name='garmin-zip-import-%s' % job_id[:8], daemon=True)
    t.start()
    return job_id
