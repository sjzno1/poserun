"""FIT summary import. Original GPS bytes never published or persisted in P1."""
import hashlib
import io
from datetime import timezone
from fitparse import FitFile

MAX_FIT_BYTES = 10 * 1024 * 1024

# Garmin FIT Profile sub_sport enums, as decoded by fitparse. An explicit
# running sport is required: e.g. treadmill is also used for fitness_equipment.
RUNNING_SUB_SPORTS = frozenset({'treadmill', 'street', 'trail', 'track', 'indoor_running'})



def parse_fit(data):
    if not data or len(data) > MAX_FIT_BYTES:
        raise ValueError('FIT 文件为空或超过 10 MB')
    try:
        fit = FitFile(io.BytesIO(data), check_crc=True)
        # Parse entire stream, including trailing CRC, before accepting any session.
        messages = list(fit.get_messages())
        sessions = [m.get_values() for m in messages if m.name == 'session']
        if len(sessions) != 1:
            raise ValueError('P1 仅接受单 session 活动 FIT；多运动请分别导出')
        s = sessions[0]
        start = s.get('start_time')
        if start is None:
            raise ValueError('缺少 session start_time')
        # 设备溯源（切片⑥）：device_info 的 manufacturer/product；无则 None（诚实 unknown，不编造）。
        device = None
        for m in messages:
            if m.name == 'device_info':
                v = m.get_values()
                man = v.get('manufacturer')
                if man is not None:
                    prod = v.get('garmin_product', v.get('product'))
                    device = '%s/%s' % (man, prod if prod is not None else 'unknown')
                    break
        sub_sport = s.get('sub_sport')
        subtype = None
        if s.get('sport') == 'running' and isinstance(sub_sport, str) and sub_sport in RUNNING_SUB_SPORTS:
            subtype = sub_sport
        return dict(start_time=start.replace(tzinfo=timezone.utc).isoformat(),
                    sport=str(s.get('sport') or 'unknown'), subtype=subtype, distance_m=s.get('total_distance'),
                    duration_s=s.get('total_timer_time'), avg_hr=s.get('avg_heart_rate'),
                    source='fit', device=device, file_sha256=hashlib.sha256(data).hexdigest())
    except Exception:
        # Parser errors may contain uploaded bytes; do not echo/log raw exceptions.
        raise ValueError('无法解析 FIT：请检查格式、CRC 和单 session 活动摘要') from None
