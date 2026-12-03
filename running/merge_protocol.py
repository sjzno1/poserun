"""字段级并发合并的**路由侧协议** helper（C.1 journal → C.2 gear → C.3 activities 单一实现源）。AGPL-3.0

背景：base_revision 的解析口径（旗标关一律静默忽略 / 旗标开非法值 400）与 409 冲突响应体的
组装，原先只在 gear_routes.make_gear_blueprint 闭包里（journal 与 gear 共用）。C.3 把同模式
收尾到活动表，activities 端点在另一个蓝图（routes.make_blueprint）里，若再抄一份就成了平行
实现——故抽到本模块，三张表的路由都调它，闭包里的旧名字保留为薄壳（调用点一字不改）。

硬契约（与 store 侧旗标一致）：
- 旗标关（active=False）：整个 base_revision 键被忽略，连非法值也不报错、不 409，
  旧客户端逐字节零变化；
- 旗标开：非法基线（null、bool、负数、非数字、非整数）→ 400，绝不静默降级为无锁写；
  store 抛 RevisionConflict → 409，响应体固定三键 error/code/conflict，
  conflict 即 store 在同一事务内读出的 payload（服务器现值全字段＋逐字段时间戳＋墓碑）。
  内部列 field_stamps_json 永不出现在载荷里（store._conflict_payload 只挑可合并字段）。
"""
from flask import jsonify

INVALID_REVISION = 'base_revision 无效：需非负整数'


def parse_base_revision(raw, present, active):
    """解析乐观锁基线版本，返回 (revision 或 None, 400 响应 或 None)。
    present=False（请求里根本没这个键）→ (None, None)：无锁写路径保留，旧客户端不被误伤。
    active=False（该表旗标关）→ (None, None)：非法值也静默忽略，关态逐字节零变化。
    整数与纯数字字符串都接受（表单/query 参数天然是字符串），其余一律 400。"""
    if not active or not present:
        return None, None
    invalid = jsonify(error=INVALID_REVISION), 400
    if isinstance(raw, bool) or raw is None:
        return None, invalid
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str) and raw.strip().isdigit():
        value = int(raw.strip())
    else:
        return None, invalid
    if value < 0:
        return None, invalid
    return value, None


def conflict_response(exc):
    """409 响应体（journal/gear/activities 同款三键，键序由 jsonify 排序，值来自 store payload）。"""
    return jsonify(error=exc.message, code='revision_conflict', conflict=exc.payload), 409


def strip_protocol_fields(data):
    """base_revision 是协议字段，不得进入可编辑字段集合（否则会被当成一次「备注改动」写入）。"""
    return {key: value for key, value in data.items() if key != 'base_revision'}
