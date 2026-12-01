# -*- coding: utf-8 -*-
"""④脱敏图片分享卡（bounded 首刀）：活动摘要 → 确定性脱敏 SVG。AGPL-3.0

隐私契约（白名单，逐条验收）：
- 卡片只含五个字段：活动日期（用户时区，默认北京时间并显示时区）、距离、时长、
  平均配速、来源标签。禁止 GPS 坐标/轨迹/地图、原始文件名、EXIF、用户 ID/账号名、
  其他账号数据、原图、notes、设备名、sha、心率、爬升——一律不进入投影。
- 缺距离不报配速、缺时长不报合计；缺测显「缺测」，不插算、不填 0。
- 仅本人手工记录和本地文件导入可生成；演示、Personal API 及未知来源不转分享。
- 纯函数、无状态、零写库：同输入字节级同输出；不建分享令牌/公开 URL/短链。
- SVG 自包含（无外链、无脚本、无 <image>），role=img＋title/desc 文字替代，
  数值右对齐＋单位邻接（同一 text 节点），全部动态文本 XML 转义。
"""
from datetime import datetime
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from .weekly_report import DEFAULT_ZONE

MISSING = '缺测'
CARD_TITLE = 'poseRun · 活动分享卡'
CARD_EVIDENCE = '未核验摘要 · 不评分 · 不诊断'
CARD_NOTICE = '仅本人本地下载 · 不生成公开链接 · 图片下载后不可撤回'

_SHAREABLE_SOURCES = {'fit': '设备导入 · 未核验', 'gpx': '设备导入 · 未核验',
                      'tcx': '设备导入 · 未核验', 'manual': '手工记录 · 未核验'}


def share_card_source_allowed(source):
    return source in _SHAREABLE_SOURCES


class ShareSourceDenied(ValueError):
    """来源未获转分享许可，不得输出预览或下载副本。"""

_LABEL_FONT = "system-ui, -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif"
_NUM_FONT = "ui-monospace, 'SF Mono', Menlo, Consolas, monospace"
_INK = '#1a2233'
_MUTED = '#5a6472'
_MISSING_INK = '#8a93a0'
_BG = '#f7f8fa'
_ACCENT = '#2f6f4f'


def _fmt_duration(seconds):
    """与前端 rmFmtDur 同口径：H 时 M 分 / M 分；缺测 → None。"""
    if seconds is None:
        return None
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m = rem // 60
    return ('%d 时 %d 分' % (h, m)) if h else ('%d 分' % m)


def _fmt_pace(distance_m, duration_s):
    """均配仅在距离与时长俱在且距离>0 时计算；否则缺测（不插算）。"""
    if distance_m is None or duration_s is None or distance_m <= 0:
        return None
    sec_per_km = float(duration_s) / (float(distance_m) / 1000.0)
    m, s = divmod(int(round(sec_per_km)), 60)
    return '%d′%02d″/km' % (m, s)


def share_card_fields(activity, zone=DEFAULT_ZONE):
    """白名单投影：只读取五个允许字段，其余键一概不碰。

    返回 dict(date, zone, distance, duration, pace, source)；缺测值为 MISSING。
    非法时区抛 ZoneInfoNotFoundError/ValueError；demo 来源抛 ValueError。
    """
    tz = ZoneInfo(zone)  # 非法时区在此抛出，路由层转 400
    source = activity.get('source')
    if source == 'demo':
        raise ValueError('演示数据不生成分享卡')
    if not share_card_source_allowed(source):
        raise ShareSourceDenied('此来源未获转分享授权，不能生成分享卡。')
    start = datetime.fromisoformat(str(activity['start_time']).replace('Z', '+00:00'))
    if start.tzinfo is None:
        raise ValueError('活动时间必须含时区')
    local = start.astimezone(tz)
    distance_m = activity.get('distance_m')
    duration_s = activity.get('duration_s')

    distance = ('%.2f km' % (float(distance_m) / 1000.0)) if distance_m is not None else MISSING
    duration = _fmt_duration(duration_s) or MISSING
    pace = _fmt_pace(distance_m, duration_s) or MISSING
    return {
        'date': local.date().isoformat(),  # 脱敏副本只保留当地日期，不披露出发时分。
        'zone': str(zone),
        'distance': distance,
        'duration': duration,
        'pace': pace,
        'source': _SHAREABLE_SOURCES[source],
    }


def _row(y, label, value):
    """标签左对齐＋数值右对齐、单位邻接（同一 text 节点）；缺测用弱色。"""
    missing = value == MISSING
    return (
        '<text x="40" y="%d" font-family="%s" font-size="15" fill="%s">%s</text>'
        '<text x="600" y="%d" text-anchor="end" font-family="%s" font-size="20" fill="%s">%s</text>'
        % (y, _LABEL_FONT, _MUTED, escape(label),
           y, _NUM_FONT, _MISSING_INK if missing else _INK, escape(value))
    )


def render_share_card_svg(activity, zone=DEFAULT_ZONE):
    """活动摘要 → 脱敏 SVG 字符串（确定性、自包含、无外链无脚本）。"""
    f = share_card_fields(activity, zone=zone)
    date_value = '%s（%s）' % (f['date'], f['zone'])
    desc = '%s · 距离 %s · 时长 %s · 均配 %s · %s。%s。' % (
        date_value, f['distance'], f['duration'], f['pace'], f['source'], CARD_NOTICE)
    rows = [
        _row(150, '活动日期', date_value),
        _row(195, '距离', f['distance']),
        _row(240, '时长', f['duration']),
        _row(285, '平均配速', f['pace']),
        _row(330, '来源', f['source']),
    ]
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 400" width="640" height="400"'
        ' role="img" aria-labelledby="scTitle scDesc">'
        '<title id="scTitle">%s</title>'
        '<desc id="scDesc">%s</desc>'
        '<rect width="640" height="400" fill="%s"/>'
        '<rect width="640" height="6" fill="%s"/>'
        '<text x="40" y="56" font-family="%s" font-size="24" font-weight="600" fill="%s">%s</text>'
        '<text x="40" y="84" font-family="%s" font-size="13" fill="%s">%s</text>'
        '%s'
        '<text x="40" y="374" font-family="%s" font-size="12" fill="%s">%s</text>'
        '</svg>'
        % (escape(CARD_TITLE), escape(desc), _BG, _ACCENT,
           _LABEL_FONT, _INK, escape(CARD_TITLE),
           _LABEL_FONT, _MUTED, escape(CARD_EVIDENCE),
           ''.join(rows),
           _LABEL_FONT, _MUTED, escape(CARD_NOTICE))
    )