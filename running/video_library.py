"""P3 缺口批切片⑧：入门动作视频库（旗标门控、只读零拷贝、授权元数据）。

红线契约（用户 2026-11-23）：
- 只读＋不向外拷贝：视频源文件始终留在媒体根目录（生产为 NAS 只读挂载），
  媒体服务就地 HTTP Range 流式读取，绝不把视频字节复制进应用目录/镜像/外部位置；
  目录清单仅元数据（标题/NAS 相对路径/类别/授权），不含视频内容。
- 媒体安全：视频路径只能由服务端按目录 id 解析（rel_path 存库，客户端绝不传路径）；
  safe_join＋realpath containment 限定在媒体根目录内，拒绝绝对路径、.. 穿越与符号链接逃逸。
- 授权合规：留作者/来源/肖像同意/授权期限字段；license_expiry 到期或 hidden
  自动下架（对普通用户不返回/不播放）；自制或书面授权，不镜像竞品视频。
- 无 LLM：不生成阈值/诊断/分数/新增证据。
"""
import uuid
from datetime import datetime, timezone
from pathlib import Path

MAX_TITLE = 120
MAX_CATEGORY = 200
MAX_REL_PATH = 500
MAX_FORMAT = 16
MAX_ANGLE = 40
MAX_TEXT_ALT = 2000
MAX_SOURCE = 200
MAX_AUTHOR = 120
MAX_CONSENT = 200

# 角度标签（路线图⑧：侧面/正面角度标注）
ANGLE_LABELS = {'side': '侧面', 'front': '正面', 'back': '背面', 'top': '俯视'}


def new_asset_id():
    """服务端随机 id（uuid4 hex，128 位不可猜）；客户端绝不传 id。"""
    return uuid.uuid4().hex


def _check_str(value, limit, label, required=False):
    if value is None:
        if required:
            raise ValueError(label + '必填')
        return None
    if not isinstance(value, str):
        raise ValueError(label + '须为字符串')
    value = value.strip()
    if required and not value:
        raise ValueError(label + '必填')
    if len(value) > limit:
        raise ValueError(label + '不能超过 %d 字' % limit)
    return value or None


def _check_expiry(value):
    """license_expiry → UTC ISO 字符串；None＝未登记期限（不视为到期）。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            raise ValueError('license_expiry 须为 ISO 8601 时间')
    else:
        raise ValueError('license_expiry 须为 ISO 8601 时间')
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def normalize_entry(entry):
    """校验＋规范化单条目录条目；返回 dict（id 服务端生成）。

    必填 title/category/rel_path；可选 format/angle/text_alt/source/author/
    consent_ref/license_expiry/hidden。rel_path 必须是媒体根内相对路径
    （拒绝绝对路径/..；媒体服务侧另有 containment 兜底）。
    """
    if not isinstance(entry, dict):
        raise ValueError('目录条目须为 dict')
    title = _check_str(entry.get('title'), MAX_TITLE, '标题', required=True)
    category = _check_str(entry.get('category'), MAX_CATEGORY, '类别', required=True)
    rel_path = _check_str(entry.get('rel_path'), MAX_REL_PATH, 'NAS 相对路径', required=True)
    if rel_path.startswith(('/', '\\')) or '\x00' in rel_path or '\n' in rel_path or '\r' in rel_path:
        raise ValueError('NAS 相对路径须为相对路径')
    if any(p in ('', '.', '..') for p in rel_path.replace('\\', '/').split('/')):
        raise ValueError('NAS 相对路径不得含 .. 或空路径段')
    angle = _check_str(entry.get('angle'), MAX_ANGLE, '角度标签')
    if angle is not None and angle not in ANGLE_LABELS:
        raise ValueError('角度标签须为 side/front/back/top')
    hidden = entry.get('hidden', False)
    if not isinstance(hidden, bool):
        raise ValueError('hidden 须为布尔')
    return {
        'id': new_asset_id(),
        'title': title,
        'category': category,
        'rel_path': rel_path,
        'format': _check_str(entry.get('format'), MAX_FORMAT, '格式'),
        'angle': angle,
        'text_alt': _check_str(entry.get('text_alt'), MAX_TEXT_ALT, '文字替代'),
        'source': _check_str(entry.get('source'), MAX_SOURCE, '授权依据'),
        'author': _check_str(entry.get('author'), MAX_AUTHOR, '作者'),
        'consent_ref': _check_str(entry.get('consent_ref'), MAX_CONSENT, '肖像同意'),
        'license_expiry': _check_expiry(entry.get('license_expiry')),
        'hidden': hidden,
    }


def build_catalog_from_manifest(manifest):
    """从目录 manifest 构建目录（仅元数据，不读视频字节）。

    manifest: dict，entries=[{title, category, rel_path, format}, ...]；
    顶层 authorization 作条目默认授权依据（条目可覆盖）；期限未登记 → None（不视为到期）。
    """
    if not isinstance(manifest, dict):
        raise ValueError('manifest 须为 dict')
    entries = manifest.get('entries')
    if not isinstance(entries, list):
        raise ValueError('manifest 须含 entries 列表')
    default_source = _check_str(manifest.get('authorization'), MAX_SOURCE, '授权依据')
    catalog = []
    for e in entries:
        item = dict(e) if isinstance(e, dict) else {}
        if not item.get('source'):
            item['source'] = default_source
        catalog.append(normalize_entry(item))
    return catalog


def is_expired(entry, now=None):
    """到期＝license_expiry 非空且 < now（UTC）；未登记期限（None）不视为到期。"""
    expiry = entry.get('license_expiry')
    if not expiry:
        return False
    now_dt = now if now is not None else datetime.now(timezone.utc)
    return datetime.fromisoformat(expiry) < now_dt


def entry_status(entry, now=None):
    """active/expired：到期优先；hidden 是独立字段（软下架），不混入状态。"""
    return 'expired' if is_expired(entry, now) else 'active'


def visible_entries(entries, now=None):
    """对普通用户可见＝未 hidden 且未到期（到期自动下架：不返回/不播放）。"""
    return [e for e in entries if not e.get('hidden') and not is_expired(e, now)]


def build_tree(entries):
    """类别树（类别路径 → 子类别/条目）；确定性顺序：类别按路径、条目按 title。

    返回 [{'category': 路径, 'items': [条目...], 'children': [子树...]}]（顶层列表，
    children 递归）。调用方保证只传已过滤条目（hidden/expired 不进树）。
    """
    root = {}
    for e in entries:
        parts = str(e.get('category') or '').split('/')
        node = root
        last = None
        for i in range(len(parts)):
            path = '/'.join(parts[:i + 1])
            if path not in node:
                node[path] = {'category': path, 'items': [], 'children': {}}
            last = node[path]
            node = last['children']
        last['items'].append(e)

    def sort_node(d):
        out = []
        for path in sorted(d):
            n = d[path]
            out.append({'category': n['category'],
                        'items': sorted(n['items'], key=lambda e: (e['title'], e['id'])),
                        'children': sort_node(n['children'])})
        return out
    return sort_node(root)


def safe_media_path(media_root, rel_path):
    """把 rel_path 解析到媒体根目录内（只读）；越界/符号链接逃逸/非法 → None。

    拒绝：非字符串/空、绝对路径、NUL、.. 或空路径段（严格，不解析后再放行）；
    realpath containment：解析后必须是媒体根内的普通文件（符号链接指向根外即拒绝）。
    本函数只读解析，绝不写。
    """
    if not isinstance(rel_path, str) or not rel_path or '\x00' in rel_path or '\n' in rel_path or '\r' in rel_path:
        return None
    if rel_path.startswith(('/', '\\')):
        return None
    parts = rel_path.replace('\\', '/').split('/')
    if any(p in ('', '.', '..') for p in parts):
        return None
    try:
        root = Path(media_root).resolve()
        candidate = root.joinpath(*parts)
        real = candidate.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    if not root.is_dir():
        return None
    if real != root and root not in real.parents:
        return None
    if not real.is_file():
        return None
    return real
