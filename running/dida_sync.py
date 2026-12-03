"""Optional local integration tables. A committed reservation precedes every task POST."""
import hashlib
import os
from pathlib import Path
import re
import secrets
import time
from urllib.parse import urlencode, urlsplit

from flask import Blueprint, abort, g, jsonify, request, send_file
from . import dida_client as remote
from .key_vault import KeyVault
from .module_settings import module_enabled

TABLES = ('dida_state', 'dida_connection', 'dida_push')
DDL = '''
CREATE TABLE IF NOT EXISTS dida_state(user_id INTEGER PRIMARY KEY, nonce TEXT NOT NULL,
 binding TEXT NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS dida_connection(user_id INTEGER PRIMARY KEY, envelope TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS dida_push(user_id INTEGER NOT NULL, day TEXT NOT NULL,
 status TEXT NOT NULL, PRIMARY KEY(user_id,day));
'''


def purge(conn, uid):
    # Even when disabled after use, account deletion removes all owner records.
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dida_state'").fetchone():
        for table in TABLES:
            conn.execute('DELETE FROM ' + table + ' WHERE user_id=?', (uid,))


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def setup(app, store, data_dir, limiter):
    enabled = app.config.setdefault('DIDA_SYNC_ENABLED', os.getenv('DIDA_SYNC_ENABLED') == '1')
    if not enabled:
        return
    for key in ('DIDA_CLIENT_ID', 'DIDA_CLIENT_SECRET', 'DIDA_REDIRECT_URI'):
        app.config.setdefault(key, os.getenv(key))
    vault = KeyVault(Path(data_dir) / 'dida-vault', use_keyring=False)
    with store.conn() as c:
        c.executescript(DDL)
    bp = Blueprint('dida', __name__, url_prefix='/api/running/dida')

    @app.get('/dida-sync')
    def dida_page():
        if not module_enabled('training_plan', 'DIDA_SYNC_ENABLED'):
            abort(404)
        response = send_file(Path(__file__).with_name('dida.html'))
        response.headers.update({'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})
        return response

    @bp.before_request
    def guard():
        if not getattr(g, 'current_user', None):
            abort(401)
        if not module_enabled('training_plan', 'DIDA_SYNC_ENABLED'):
            abort(404)
        if request.method == 'POST' and not request.is_json:
            abort(415)

    def config():
        client, secret, uri = (app.config[k] for k in ('DIDA_CLIENT_ID', 'DIDA_CLIENT_SECRET', 'DIDA_REDIRECT_URI'))
        u = urlsplit(uri or '')
        if not (client and secret and u.scheme == 'https' and u.hostname and u.path == '/dida-sync' and not u.query and not u.fragment and not u.username):
            abort(503, '滴答 OAuth 尚未配置')
        return client, secret, uri

    def binding():
        # Actual poseRun API requests carry the login bearer, not a Flask session id.
        credential = request.headers.get('Authorization')
        if not credential:
            abort(401)
        return digest(credential)

    def data():
        value = request.get_json(silent=True)
        if not isinstance(value, dict):
            abort(400)
        return value

    @bp.get('/status')
    def status():
        with store.conn() as c:
            connected = c.execute('SELECT 1 FROM dida_connection WHERE user_id=?', (g.current_user['id'],)).fetchone()
        return jsonify(connected=bool(connected))

    @bp.post('/connect')
    def connect():
        uid = g.current_user['id']
        client, _, uri = config()
        nonce = secrets.token_urlsafe(32)
        with store.conn() as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute('SELECT 1 FROM dida_connection WHERE user_id=?', (uid,)).fetchone():
                return jsonify(error='请先断开已有连接'), 409
            c.execute('INSERT OR REPLACE INTO dida_state VALUES (?,?,?,?)',
                      (uid, digest(nonce), binding(), int(time.time()) + 600))
        return jsonify(url='https://' + remote.AUTH + '/oauth/authorize?' + urlencode(dict(
            client_id=client, redirect_uri=uri, state=nonce, scope=remote.SCOPE, response_type='code')))

    @bp.post('/callback')
    def callback():
        body, uid = data(), g.current_user['id']
        client, secret, uri = config()
        state = body.get('state')
        if not isinstance(state, str) or len(state) > 128:
            abort(400)
        # Keep the write lock across exchange so unlink/deletion cannot resurrect a token.
        with store.conn() as c:
            if not c.execute('DELETE FROM dida_state WHERE user_id=? AND nonce=? AND binding=? AND expires>?',
                             (uid, digest(state), binding(), time.time())).rowcount:
                return jsonify(error='授权请求已失效'), 400
            code = body.get('code')
            if not isinstance(code, str) or not code or len(code) > 4096:
                return jsonify(error='授权未完成'), 400
            try:
                envelope = vault.encrypt(remote.exchange(client, secret, uri, code))
            except (remote.DidaError, ValueError, OSError):
                return jsonify(error='授权失败，请重新连接'), 502
            c.execute('INSERT INTO dida_connection VALUES (?,?)', (uid, envelope))
        return jsonify(connected=True)

    @bp.post('/disconnect')
    def disconnect():
        uid = g.current_user['id']
        with store.conn() as c:
            c.execute('DELETE FROM dida_state WHERE user_id=?', (uid,))
            row = c.execute('SELECT envelope FROM dida_connection WHERE user_id=?', (uid,)).fetchone()
            if row:
                try:
                    remote.revoke(vault.decrypt(row[0]))
                except (remote.DidaError, ValueError, OSError):
                    return jsonify(error='撤销未确认，连接已保留，可重试或在滴答端撤权'), 502
                c.execute('DELETE FROM dida_connection WHERE user_id=?', (uid,))
        return jsonify(connected=False)

    @bp.post('/push')
    def push():
        uid, body = g.current_user['id'], data()
        day, project = body.get('date'), body.get('projectId')
        if not isinstance(day, str) or not isinstance(project, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', project):
            abort(400)
        current = store.current_plan(uid)
        item = next((x for x in current['plan']['days'] if x['date'] == day), None) if current else None
        if not item:
            return jsonify(error='本人当前计划中没有该日期'), 404
        stamp = day + 'T00:00:00+0800'
        payload = dict(projectId=project, title='训练计划 · ' + item['text'], isAllDay=True,
                       timeZone='Asia/Shanghai', startDate=stamp, dueDate=stamp)
        with store.conn() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT envelope FROM dida_connection WHERE user_id=?', (uid,)).fetchone()
            if not row:
                return jsonify(error='尚未连接滴答'), 409
            try:
                token = vault.decrypt(row[0])
            except (ValueError, OSError):
                return jsonify(error='无法解密连接'), 503
            if not c.execute("INSERT OR IGNORE INTO dida_push VALUES (?,?,'reserved')", (uid, day)).rowcount:
                status = c.execute('SELECT status FROM dida_push WHERE user_id=? AND day=?', (uid, day)).fetchone()[0]
                if status == 'sent':
                    return jsonify(status='already_sent')
                return jsonify(error='此前提交结果未确认，请在滴答核对；不会重复创建'), 409
        try:
            remote.create(token, payload)
        except remote.DidaError:
            return jsonify(error='推送结果未确认，请在滴答核对；不会自动重试'), 502
        with store.conn() as c:
            c.execute("UPDATE dida_push SET status='sent' WHERE user_id=? AND day=?", (uid, day))
        return jsonify(status='sent')

    if limiter is not None:
        limiter.limit('10 per minute')(bp)
    app.register_blueprint(bp)
