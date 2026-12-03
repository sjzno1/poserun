"""跑鞋＋训练日志路由（P2 第二切片）。GEAR_ENABLED 关闭时全部 404 回退。AGPL-3.0

C.1 字段级并发合并（journal）：JOURNAL_FIELD_MERGE_ENABLED 默认关 → 带 base_revision 的请求
体一律按旧行为忽略（不 409、不新增响应键），旧客户端逐字节零变化；开启后 PATCH/DELETE 的
base_revision 参与乐观锁，冲突返回 409＋服务器当前行全字段值与各字段更新时间戳。

C.2 同模式扩展至装备（gear）：GEAR_FIELD_MERGE_ENABLED 默认关（独立旗标，与 journal 互不
牵连）→ gear 端点行为与基线逐字节一致；开启后 PATCH /gear/<id> 与 POST /gear/<id>/retire
的 base_revision 参与乐观锁，冲突返回 409＋服务器现值全字段＋逐字段时间戳＋墓碑
（retired_on 作为字段值、deleted_at 作为墓碑呈现）。协议字段剔除与非法基线 400 语义照
journal 既有写法，parse_revision/409 组装共用同一批 helper。
"""
from flask import Blueprint, current_app, g, jsonify, request
from . import running_store as _rs
from .merge_protocol import conflict_response, parse_base_revision, strip_protocol_fields
from .running_store import JournalDateConflict, JournalRevisionConflict, RevisionConflict

GEAR_EVIDENCE = '已导入活动内合计 · 未核验'
JOURNAL_EVIDENCE = '跑者自填 · 未核验'


def make_gear_blueprint(store):
    bp = Blueprint('gear_journal', __name__, url_prefix='/api/running')

    @bp.before_request
    def gate():
        if not getattr(g, 'current_user', None):
            return jsonify(error='请先登录'), 401
        if not current_app.config['GEAR_ENABLED']:
            return jsonify(error='跑鞋与训练日志未开启'), 404

    def uid():
        return g.current_user['id']

    def json_body():
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else None

    def merge_on():
        # 单一事实来源 = running_store 模块级旗标（register_running 从 env/config 同步）。
        return bool(_rs.JOURNAL_FIELD_MERGE_ENABLED)

    def gear_merge_on():
        # C.2 gear 独立旗标（journal 开不代表 gear 开，两表可分别灰度）。
        return bool(_rs.GEAR_FIELD_MERGE_ENABLED)

    def parse_revision(raw, present, on=None):
        """解析乐观锁基线版本，返回 (revision 或 None, 400 响应 或 None)。
        on=None 用 journal 旗标（C.1 既有调用点一字不动）；gear 调用点传 gear_merge_on。
        旗标关 → 一律 (None, None)：整个键/参数被忽略，连非法值也不报错（旧客户端零变化）。
        旗标开 → 非法值（null、bool、负数、非数字、非整数）按 400，绝不静默降级为无锁写。
        C.3 起实现体在 running/merge_protocol.py（journal/gear/activities 单一实现源），
        此处保留同名薄壳委托——旗标语义、文案与状态码逐字节不变。"""
        active = merge_on() if on is None else on()
        return parse_base_revision(raw, present, active)

    # ---- 跑鞋 ----

    @bp.get('/gear')
    def gear_list():
        include_retired = request.args.get('include_retired') == '1'
        return jsonify(gear=store.gear_rows(uid(), include_retired=include_retired),
                       default_gear_id=store.default_gear(uid()),
                       evidence_status=GEAR_EVIDENCE, score=None)

    @bp.post('/gear')
    def gear_create():
        data = json_body()
        if data is None:
            return jsonify(error='请求体无效'), 400
        try:
            row = store.add_gear(uid(), data)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        return jsonify(gear=row, evidence_status=GEAR_EVIDENCE, score=None), 201

    @bp.get('/gear/default')
    def gear_default_get():
        gid = store.default_gear(uid())
        return jsonify(gear_id=gid, gear=store.gear(uid(), gid) if gid is not None else None)

    @bp.put('/gear/default')
    def gear_default_set():
        data = json_body()
        if data is None or 'gear_id' not in data:
            return jsonify(error='请求体无效'), 400
        try:
            gid = int(data['gear_id'])
        except (TypeError, ValueError):
            return jsonify(error='跑鞋 ID 无效'), 400
        if store.set_default_gear(uid(), gid) is None:
            return jsonify(error='跑鞋不存在'), 404
        return jsonify(gear_id=gid)

    @bp.delete('/gear/default')
    def gear_default_clear():
        store.clear_default_gear(uid())
        return jsonify(gear_id=None)

    @bp.get('/gear/<int:gid>')
    def gear_detail(gid):
        gear = store.gear(uid(), gid)
        if gear is None:
            return jsonify(error='跑鞋不存在'), 404
        return jsonify(gear=gear, evidence_status=GEAR_EVIDENCE, score=None)

    @bp.patch('/gear/<int:gid>')
    def gear_update(gid):
        data = json_body()
        if data is None:
            return jsonify(error='请求体无效'), 400
        revision, bad = parse_revision(data.get('base_revision'), 'base_revision' in data,
                                       on=gear_merge_on)
        if bad is not None:
            return bad
        if gear_merge_on():
            # base_revision 是协议字段，不进入 gear 可编辑字段集合（照 journal 既有剔除写法）。
            data = strip_protocol_fields(data)
        try:
            row = store.update_gear(uid(), gid, data, base_revision=revision)
        except RevisionConflict as exc:
            # 409 + 服务器现值全字段 + 各字段更新时间戳 + 墓碑（同事务内读出，与拒绝写入一致）。
            return conflict_response(exc)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if row is None:
            return jsonify(error='跑鞋不存在或已退役'), 404
        return jsonify(gear=row)

    @bp.post('/gear/<int:gid>/retire')
    def gear_retire(gid):
        data = json_body() or {}
        revision, bad = parse_revision(data.get('base_revision'), 'base_revision' in data,
                                       on=gear_merge_on)
        if bad is not None:
            return bad
        try:
            result = store.retire_gear(uid(), gid, data.get('retired_on'), base_revision=revision)
        except RevisionConflict as exc:
            # 破坏性操作：冲突不自动合并、不自动重试，409 载荷含墓碑供前端明示「退役保持退役」。
            return conflict_response(exc)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if result is None:
            return jsonify(error='跑鞋不存在'), 404
        if result is False:
            return jsonify(error='该跑鞋已退役'), 400
        return jsonify(retired=True)

    # ---- 活动↔跑鞋关联（每活动至多一双鞋） ----

    @bp.get('/activities/<int:aid>/gear')
    def activity_gear_get(aid):
        link = store.activity_gear(uid(), aid)
        if link is None:
            return jsonify(error='活动不存在'), 404
        return jsonify(link=link or None)

    @bp.put('/activities/<int:aid>/gear')
    def activity_gear_put(aid):
        data = json_body()
        if data is None or 'gear_id' not in data:
            return jsonify(error='请求体无效'), 400
        try:
            gid = int(data['gear_id'])
        except (TypeError, ValueError):
            return jsonify(error='跑鞋 ID 无效'), 400
        link = store.link_gear(uid(), aid, gid)
        if link is None:
            return jsonify(error='活动或跑鞋不存在'), 404
        return jsonify(link=link)

    @bp.delete('/activities/<int:aid>/gear')
    def activity_gear_delete(aid):
        result = store.unlink_gear(uid(), aid)
        if result is None:
            return jsonify(error='活动不存在'), 404
        if result is False:
            return jsonify(error='该活动未关联跑鞋'), 404
        return jsonify(unlinked=True)

    # ---- 训练日志 ----

    @bp.get('/journal')
    def journal_list():
        try:
            limit = min(max(int(request.args.get('limit', 200)), 1), 500)
            rows = store.journal_list(uid(), request.args.get('from'), request.args.get('to'), limit)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        # 列表投影不含 private_notes（SQL 层隔离）；私密备注仅本人详情可见。
        return jsonify(journal=rows, evidence_status=JOURNAL_EVIDENCE, score=None)

    @bp.post('/journal')
    def journal_create():
        data = json_body()
        if data is None:
            return jsonify(error='请求体无效'), 400
        try:
            row = store.add_journal(uid(), data)
        except JournalDateConflict as exc:
            return jsonify(error=str(exc)), 409
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        return jsonify(journal=row, evidence_status=JOURNAL_EVIDENCE, score=None), 201

    @bp.get('/journal/<int:jid>')
    def journal_detail(jid):
        row = store.journal(uid(), jid)
        if row is None:
            return jsonify(error='日志不存在'), 404
        return jsonify(journal=row, evidence_status=JOURNAL_EVIDENCE, score=None)

    @bp.patch('/journal/<int:jid>')
    def journal_update(jid):
        data = json_body()
        if data is None:
            return jsonify(error='请求体无效'), 400
        revision, bad = parse_revision(data.get('base_revision'), 'base_revision' in data)
        if bad is not None:
            return bad
        if merge_on():
            # base_revision 是协议字段，不进入 journal 可编辑字段集合。
            data = strip_protocol_fields(data)
        try:
            row = store.update_journal(uid(), jid, data, base_revision=revision)
        except JournalRevisionConflict as exc:
            # 409 + 服务器当前行全字段值 + 各字段更新时间戳（同事务内读出，与拒绝写入一致）。
            return conflict_response(exc)
        except JournalDateConflict as exc:
            return jsonify(error=str(exc)), 409
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if row is None:
            return jsonify(error='日志不存在'), 404
        return jsonify(journal=row, revision=row['revision'])

    @bp.delete('/journal/<int:jid>')
    def journal_delete(jid):
        # DELETE 也支持乐观锁：优先 query 参数，其次 JSON 体（旧客户端两者都不带 → 零变化）。
        if 'base_revision' in request.args:
            raw, present = request.args.get('base_revision'), True
        else:
            body = json_body()
            raw = body.get('base_revision') if isinstance(body, dict) else None
            present = isinstance(body, dict) and 'base_revision' in body
        revision, bad = parse_revision(raw, present)
        if bad is not None:
            return bad
        try:
            result = store.delete_journal(uid(), jid, base_revision=revision)
        except JournalRevisionConflict as exc:
            return conflict_response(exc)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if result is None:
            return jsonify(error='日志不存在'), 404
        if result is False:
            return jsonify(error='该日志已删除'), 400
        return jsonify(deleted=True)

    @bp.get('/journal/<int:jid>/revisions')
    def journal_revisions(jid):
        rows = store.journal_revisions(uid(), jid)
        if rows is None:
            return jsonify(error='日志不存在'), 404
        return jsonify(revisions=rows)

    return bp