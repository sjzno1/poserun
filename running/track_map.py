"""P2 切片5：轨迹抽取＋抽稀（离线轨迹地图的数据层）。AGPL-3.0

additive：摘要导入契约（parse_upload）不变；原始文件仍不落盘。
仅当 TRACK_MAP_ENABLED=1 时，导入成功后 best-effort 持久化抽稀轨迹点。
抽稀策略：超长轨迹先等距预抽稀（≤2×上限）→ Douglas-Peucker（米制投影，
容差 2m，迭代实现防递归溢出）→ 仍超限则等距封顶；每一步都保留首尾。

P2 切片③（分面图）additive 扩展：三格式逐点额外提取 hr/cad/speed，
extract_track_points 统一推导 pace；build_metric_samples 另存等距采样指标序列
（独立于几何抽稀，保指标保真度）。缺测一律 None，不伪造/不插值/不补零。
simplify_track 输出契约不变（仍仅 {lat,lon,ele,time}）。
"""
import io
import math
from datetime import datetime, timezone
from xml.etree import ElementTree

MAX_TRACK_POINTS = 2000
MAX_METRIC_SAMPLES = 500        # 分面图指标序列等距采样上限（独立于几何抽稀，保指标保真度）
DP_EPSILON_M = 2.0
_EARTH_R = 6371000.0
_DEG2M = _EARTH_R * math.pi / 180.0


def _parse_iso(value):
    """ISO-8601（含 Z/时区）→ aware datetime；缺测/不可解析 → None。"""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _haversine_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * _EARTH_R * math.asin(min(1.0, math.sqrt(a)))


def _valid_coord(lat, lon):
    return (lat is not None and lon is not None
            and math.isfinite(lat) and math.isfinite(lon)
            and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0)


def _float_or_none(value):
    try:
        out = float(value)
        return out if math.isfinite(out) else None
    except (TypeError, ValueError):
        return None


def _int_or_none(value):
    v = _float_or_none(value)
    return int(round(v)) if v is not None else None


def _gpx_points(data):
    root = ElementTree.fromstring(data)
    points = []
    for node in root.iter():
        if not node.tag.endswith('}trkpt') and node.tag != 'trkpt':
            continue
        lat = _float_or_none(node.get('lat'))
        lon = _float_or_none(node.get('lon'))
        if not _valid_coord(lat, lon):
            continue
        ele = time = None
        for child in node:
            tag = child.tag.rsplit('}', 1)[-1]
            if tag == 'ele':
                ele = _float_or_none(child.text)
            elif tag == 'time':
                time = (child.text or '').strip() or None
        # gpxtpx:TrackPointExtension 扩展（hr/cad/speed 为 trkpt 孙节点）；GPX cad 已是全步频，不×2
        hr = cad = speed = None
        for desc in node.iter():
            dtag = desc.tag.rsplit('}', 1)[-1]
            if dtag == 'hr' and hr is None:
                hr = _int_or_none(desc.text)
            elif dtag == 'cad' and cad is None:
                cad = _int_or_none(desc.text)
            elif dtag == 'speed' and speed is None:
                speed = _float_or_none(desc.text)
        points.append({'lat': lat, 'lon': lon, 'ele': ele, 'time': time,
                       'hr': hr, 'cad': cad, 'speed': speed})
    return points


def _tcx_points(data):
    root = ElementTree.fromstring(data)
    points = []
    for node in root.iter():
        if not node.tag.endswith('}Trackpoint') and node.tag != 'Trackpoint':
            continue
        lat = lon = ele = time = None
        hr = cad = speed = None
        for child in node:
            tag = child.tag.rsplit('}', 1)[-1]
            if tag == 'Position':
                for pos in child:
                    ptag = pos.tag.rsplit('}', 1)[-1]
                    if ptag == 'LatitudeDegrees':
                        lat = _float_or_none(pos.text)
                    elif ptag == 'LongitudeDegrees':
                        lon = _float_or_none(pos.text)
            elif tag == 'AltitudeMeters':
                ele = _float_or_none(child.text)
            elif tag == 'Time':
                time = (child.text or '').strip() or None
            elif tag == 'HeartRateBpm':
                for v in child:
                    if v.tag.rsplit('}', 1)[-1] == 'Value':
                        hr = _int_or_none(v.text)
            elif tag == 'Cadence':
                cad = _int_or_none(child.text)   # TCX 跑步 Cadence 为全步频，不×2
        # TPX 扩展 Speed（m/s），位于 Extensions 孙节点
        for desc in node.iter():
            if desc.tag.rsplit('}', 1)[-1] == 'Speed' and speed is None:
                speed = _float_or_none(desc.text)
        if not _valid_coord(lat, lon):
            continue
        points.append({'lat': lat, 'lon': lon, 'ele': ele, 'time': time,
                       'hr': hr, 'cad': cad, 'speed': speed})
    return points


def _fit_points(data):
    try:
        from fitparse import FitFile
        fit = FitFile(io.BytesIO(data), check_crc=False)
        points = []
        for msg in fit.get_messages('record'):
            lat = msg.get_value('position_lat')
            lon = msg.get_value('position_long')
            if lat is None or lon is None:
                continue
            # FIT 位置单位为 semicircles：deg = semi * 180 / 2^31
            lat = lat * (180.0 / 2 ** 31)
            lon = lon * (180.0 / 2 ** 31)
            if not _valid_coord(lat, lon):
                continue
            ele = msg.get_value('enhanced_altitude')
            if ele is None:
                ele = msg.get_value('altitude')
            ts = msg.get_value('timestamp')
            hr = _int_or_none(msg.get_value('heart_rate'))
            # FIT record.cadence 单位 rpm=cycles/min；跑步一个 cycle＝一个复步（两步），
            # 全步频 = (cadence + fractional_cadence) × 2（真实 Fenix5 样本实证，见证据）。
            raw_cad = _float_or_none(msg.get_value('cadence'))
            cad = None
            if raw_cad is not None:
                frac = _float_or_none(msg.get_value('fractional_cadence')) or 0.0
                cad = int(round((raw_cad + frac) * 2))
            speed = _float_or_none(msg.get_value('enhanced_speed'))
            if speed is None:
                speed = _float_or_none(msg.get_value('speed'))
            points.append({'lat': lat, 'lon': lon,
                           'ele': _float_or_none(ele),
                           'time': ts.isoformat() if hasattr(ts, 'isoformat') else None,
                           'hr': hr, 'cad': cad, 'speed': speed})
        return points
    except Exception:
        return []  # best-effort：FIT 轨迹抽取失败不影响摘要导入


def _derive_pace(points):
    """逐点配速（min/km）。速度优先；否则相邻点后向差分（haversine 米制＋时间秒差）。

    首点（无 speed）、无时间、无位移 → None。就地追加 'pace' 键并返回 points。
    """
    prev = None
    for p in points:
        speed = p.get('speed')
        pace = None
        if speed is not None and speed > 0:
            pace = 1000.0 / (speed * 60.0)
        else:
            t = _parse_iso(p.get('time'))
            if prev is not None and t is not None:
                pt, plat, plon = prev
                dt = (t - pt).total_seconds()
                dist = _haversine_m(plat, plon, p['lat'], p['lon'])
                if dt > 0 and dist > 0:
                    pace = (dt / 60.0) / (dist / 1000.0)
        p['pace'] = pace
        t = _parse_iso(p.get('time'))
        if t is not None:
            prev = (t, p['lat'], p['lon'])
    return points


def extract_track_points(filename, data):
    """按扩展名分发抽取轨迹点（与 parse_upload 同口径）；无 GPS/失败 → []。

    逐点含 {lat,lon,ele,time,hr,cad,speed,pace}；缺测 None。
    """
    ext = str(filename or '').lower().rsplit('.', 1)[-1]
    try:
        if ext == 'gpx':
            points = _gpx_points(data)
        elif ext == 'tcx':
            points = _tcx_points(data)
        elif ext == 'fit':
            points = _fit_points(data)
        else:
            return []
    except ElementTree.ParseError:
        return []
    except Exception:
        return []
    return _derive_pace(points)


def _uniform_indices(n, cap):
    """等距抽稀索引，保留首尾（n>cap）。"""
    if n <= cap:
        return list(range(n))
    seen = []
    last = -1
    for i in range(cap):
        idx = round(i * (n - 1) / (cap - 1))
        if idx != last:
            seen.append(idx)
            last = idx
    return seen


def _dp_keep(xy, epsilon):
    """迭代 Douglas-Peucker：返回保留点索引（含首尾）。xy 为米制平面坐标。"""
    n = len(xy)
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        ax, ay = xy[a]
        bx, by = xy[b]
        dx, dy = bx - ax, by - ay
        seg = math.hypot(dx, dy)
        dmax, idx = -1.0, a
        for i in range(a + 1, b):
            px, py = xy[i]
            if seg == 0.0:
                d = math.hypot(px - ax, py - ay)
            else:
                d = abs(dy * px - dx * py + bx * ay - by * ax) / seg
            if d > dmax:
                dmax, idx = d, i
        if dmax > epsilon:
            keep[idx] = True
            stack.append((a, idx))
            stack.append((idx, b))
    return [i for i in range(n) if keep[i]]


def simplify_track(points, max_points=MAX_TRACK_POINTS):
    """抽稀到 ≤max_points，保留首尾；lat/lon 6 位小数（≈0.11m）、ele 1 位。

    少于 2 点返回 []（不成轨迹）。超长轨迹先等距预抽稀到 2×上限，
    再做 DP（容差 2m），最后等距封顶——最坏 O((2×上限)²)，导入耗时可控。
    输出契约不变：仅 {lat,lon,ele,time}（地图几何用，指标序列另见 build_metric_samples）。
    """
    pts = [p for p in points if _valid_coord(p.get('lat'), p.get('lon'))]
    n = len(pts)
    if n < 2:
        return []
    if n > 2 * max_points:
        pts = [pts[i] for i in _uniform_indices(n, 2 * max_points)]
        n = len(pts)
    lat0 = pts[0]['lat']
    k = math.cos(math.radians(lat0))
    xy = [(p['lon'] * k * _DEG2M, p['lat'] * _DEG2M) for p in pts]
    kept = _dp_keep(xy, DP_EPSILON_M)
    if len(kept) > max_points:
        kept = [kept[i] for i in _uniform_indices(len(kept), max_points)]
    out = []
    for i in kept:
        p = pts[i]
        ele = p.get('ele')
        out.append({'lat': round(p['lat'], 6), 'lon': round(p['lon'], 6),
                    'ele': round(ele, 1) if isinstance(ele, (int, float)) and math.isfinite(ele) else None,
                    'time': p.get('time')})
    return out


def build_metric_samples(points, max_samples=MAX_METRIC_SAMPLES):
    """分面图指标序列：在完整抽取点上累计距离/时间，再按索引等距采样（首尾必留）。

    不复用几何抽稀点（DP 会丢指标保真度）。每采样点
    {d_m,t_s,hr,cad,pace,ele}；缺测 None，不补零。<2 有效点 → []。
    横轴距离 d_m（米），t_s 为相对首点_elapsed 秒（无时间→None）。
    """
    pts = [p for p in points if _valid_coord(p.get('lat'), p.get('lon'))]
    n = len(pts)
    if n < 2:
        return []
    # 完整序列上累计 haversine 距离与相对时间
    cum = [0.0] * n
    elapsed: list = [None] * n
    t0 = _parse_iso(pts[0].get('time'))
    if t0 is not None:
        elapsed[0] = 0.0
    for i in range(1, n):
        cum[i] = cum[i - 1] + _haversine_m(pts[i - 1]['lat'], pts[i - 1]['lon'],
                                           pts[i]['lat'], pts[i]['lon'])
        t = _parse_iso(pts[i].get('time'))
        if t0 is not None and t is not None:
            elapsed[i] = (t - t0).total_seconds()
    indices = _uniform_indices(n, max_samples) if n > max_samples else list(range(n))
    samples = []
    for i in indices:
        p = pts[i]
        ele = p.get('ele')
        pace = p.get('pace')
        samples.append({
            'd_m': round(cum[i], 1),
            't_s': round(elapsed[i], 1) if elapsed[i] is not None else None,
            'hr': _int_or_none(p.get('hr')),
            'cad': _int_or_none(p.get('cad')),
            'pace': round(pace, 3) if isinstance(pace, (int, float)) and math.isfinite(pace) else None,
            'ele': round(ele, 1) if isinstance(ele, (int, float)) and math.isfinite(ele) else None,
        })
    return samples