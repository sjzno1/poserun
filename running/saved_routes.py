"""收藏路线路由（P2 缺口批切片②）。SAVED_ROUTES_ENABLED 关闭时全部 404 回退。AGPL-3.0

命名轨迹快照：仅本人；收藏时冻结点集/距离/爬升；源活动软删后快照仍可见；
取消收藏仅删快照，不影响源活动。不评分、不诊断、不外发。
"""
from flask import Blueprint, current_app, g, jsonify, request
from .module_settings import module_enabled

ROUTE_EVIDENCE = '本人收藏轨迹快照 · 未核验'


def make_saved_routes_blueprint(store):
    bp = Blueprint('saved_routes', __name__, url_prefix='/api/running')

    @bp.before_request
    def gate():
        if not getattr(g, 'current_user', None):
            return jsonify(error='请先登录'), 401
        if not module_enabled('track', 'SAVED_ROUTES_ENABLED'):
            return jsonify(error='收藏路线未开启'), 404

    def uid():
        return g.current_user['id']

    @bp.get('/routes')
    def route_list():
        return jsonify(routes=store.routes(uid()), evidence_status=ROUTE_EVIDENCE, score=None)

    @bp.post('/routes')
    def route_save():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error='请求体无效'), 400
        try:
            aid = int(data.get('activity_id'))
        except (TypeError, ValueError):
            return jsonify(error='活动编号无效'), 400
        name = data.get('name')
        if not isinstance(name, str) or not name.strip():
            return jsonify(error='路线名称必填'), 400
        activity = store.activity(uid(), aid)
        if activity is None:
            return jsonify(error='活动不存在'), 404
        track = store.activity_track(uid(), aid)
        if track is None or not track['points']:
            return jsonify(error='该活动没有轨迹数据，无法收藏路线'), 400
        try:
            route = store.save_route(uid(), name, aid, track['points'])
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        return jsonify(route=route, evidence_status=ROUTE_EVIDENCE, score=None), 201

    @bp.get('/routes/<int:rid>')
    def route_detail(rid):
        route = store.route(uid(), rid)
        if route is None:
            return jsonify(error='路线不存在'), 404
        return jsonify(route=route, evidence_status=ROUTE_EVIDENCE, score=None)

    @bp.delete('/routes/<int:rid>')
    def route_delete(rid):
        if not store.delete_route(uid(), rid):
            return jsonify(error='路线不存在'), 404
        return jsonify(deleted=True)

    return bp
