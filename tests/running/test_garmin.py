from datetime import date, timedelta
import os
import time
import pytest
from test_activities import web
from running.key_vault import KeyVault
from running.garmin_client import GarminClient, GarminError, validate_key, BASE


def test_demo_connect_sync_disconnect_never_masquerades_as_real(web):
    # 切片⑧起 UI 不再提供演示模式；后端 demo 路径保留仅供本测试 harness 使用。
    c, uid, app = web
    expiry=(date.today()+timedelta(days=30)).isoformat()
    assert c.post('/api/running/garmin/connect',json={'mode':'demo','expiry':expiry}).status_code == 200
    status=c.get('/api/running/garmin').json
    assert status['mode']=='demo' and status['status']=='demo'
    assert 'key' not in status and 'key_encrypted' not in status
    assert c.post('/api/running/garmin/sync').json['added']==1
    assert c.post('/api/running/garmin/sync').json['added']==0
    assert c.get('/api/running/activities').json['activities'][0]['source']=='demo'
    assert c.get('/api/running/dashboard').json['weekly_km']==0
    uid[0]=2
    assert c.get('/api/running/garmin').json['status']=='disconnected'
    uid[0]=1
    assert c.delete('/api/running/garmin').status_code==200
    assert c.get('/api/running/garmin').json['status']=='disconnected'
    assert len(c.get('/api/running/activities').json['activities'])==1
    assert c.post('/api/running/garmin/sync').status_code==409


@pytest.mark.parametrize('key',['','a b','a\nb',' a','密钥',None])
def test_key_validation(key):
    with pytest.raises(ValueError): validate_key(key)


def test_encrypted_fallback_reopens_and_permissions(tmp_path):
    vault=KeyVault(tmp_path, use_keyring=False)
    secret='SYNTHETIC-TEST-KEY-DO-NOT-USE'
    encrypted=vault.encrypt(secret)
    assert secret not in encrypted
    assert KeyVault(tmp_path,use_keyring=False).decrypt(encrypted)==secret
    assert os.stat(tmp_path/'garmin-vault.key').st_mode & 0o777 == 0o600


def test_secure_keyring_master_is_reused_without_file(tmp_path,monkeypatch):
    import keyring
    saved={}
    class SecureBackend:
        __module__='keyring.backends.macOS'
        def get_password(self,service,name): return saved.get((service,name))
        def set_password(self,service,name,value): saved[(service,name)]=value
    monkeypatch.setattr(keyring,'get_keyring',lambda:SecureBackend())
    vault=KeyVault(tmp_path)
    encrypted=vault.encrypt('SYNTHETIC-ONLY')
    assert vault.backend=='os-keyring'
    assert KeyVault(tmp_path).decrypt(encrypted)=='SYNTHETIC-ONLY'
    assert not (tmp_path/'garmin-vault.key').exists()
    assert len(saved)==1


def test_fallback_rejects_publicly_readable_master(tmp_path):
    path=tmp_path/'garmin-vault.key'
    path.write_bytes(b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    path.chmod(0o644)
    with pytest.raises(ValueError):KeyVault(tmp_path,use_keyring=False).encrypt('SYNTHETIC-ONLY')


def test_client_token_exchange_retry_and_secret_safe_errors():
    calls=[]
    answers=[(200,b'{"access_token":"MOCK-TOKEN","expires_in":3600}'),(429,b'error'),(200,b'[]')]
    def transport(method,url,headers):
        calls.append((method,url,headers));return answers.pop(0)
    client=GarminClient('SYNTHETIC-KEY',transport=transport,sleep=lambda _:None)
    assert client.list_activities()==[]
    assert calls[0][0]=='POST'
    # 官方 SDK 契约：Authorization: ApiKey <key>，官方 token 路径
    assert calls[0][2]['Authorization']=='ApiKey SYNTHETIC-KEY'
    assert calls[0][2]['Accept']=='*/*'
    assert calls[1][2]['Authorization']=='Bearer MOCK-TOKEN'
    assert calls[0][1].startswith(BASE+'/')
    assert calls[0][1] == BASE+'/personalapitoken-service/personal-api/personal-api-key/token'
    def failing(*args): raise RuntimeError('SYNTHETIC-KEY MOCK-TOKEN')
    client=GarminClient('SYNTHETIC-KEY',transport=failing,sleep=lambda _:None)
    with pytest.raises(GarminError) as exc: client.test_key()
    assert 'SYNTHETIC-KEY' not in str(exc.value)
    assert 'MOCK-TOKEN' not in str(exc.value)


def _jwt(exp):
    import base64, json as _json
    def b64(d):
        return base64.urlsafe_b64encode(d).rstrip(b'=').decode()
    return b64(b'{"alg":"none"}')+'.'+b64(_json.dumps({'exp':exp}).encode())+'.'+b64(b'sig')


def test_token_official_path_success_single_post():
    calls=[]
    def transport(method,url,headers):
        calls.append((method,url,headers))
        return 200,(_jwt(int(time.time())+3600)).encode()
    client=GarminClient('SYNTHETIC-KEY',transport=transport,sleep=lambda _:None)
    client.test_key()
    assert len(calls)==1 and calls[0][0]=='POST'
    assert calls[0][1]==BASE+'/personalapitoken-service/personal-api/personal-api-key/token'
    assert calls[0][2]=={'Authorization':'ApiKey SYNTHETIC-KEY','Accept':'*/*'}


def test_token_official_rejected_falls_back_to_legacy():
    calls=[]
    def transport(method,url,headers):
        calls.append((method,url,headers))
        if url==BASE+'/personalapitoken-service/personal-api/personal-api-key/token':
            return 404,b''
        assert url==BASE+'/personalapitoken-service/personal-api-token'
        return 200,b'{"access_token":"MOCK-LEGACY-TOKEN","expires_in":3600}'
    client=GarminClient('SYNTHETIC-KEY',transport=transport,sleep=lambda _:None)
    client.test_key()
    assert [c[1] for c in calls]==[
        BASE+'/personalapitoken-service/personal-api/personal-api-key/token',
        BASE+'/personalapitoken-service/personal-api-token']
    # legacy 契约：ApiKey 头＋Accept application/json，不带 Authorization
    assert calls[1][2]=={'ApiKey':'SYNTHETIC-KEY','Accept':'application/json'}
    assert client._token=='MOCK-LEGACY-TOKEN'
    # 仅 400/404/405 触发回退；5xx 重试后直接抛错不回退
    calls.clear()
    def always500(method,url,headers):
        calls.append(url);return 500,b''
    client=GarminClient('SYNTHETIC-KEY',transport=always500,sleep=lambda _:None)
    with pytest.raises(GarminError):
        client.test_key()
    assert all(u.endswith('/personal-api-key/token') for u in calls)


def test_token_both_paths_fail_raises_without_secret():
    def transport(method,url,headers):
        if url.endswith('/personal-api-key/token'):
            return 400,b'{"error":"bad request"}'
        return 404,b''
    client=GarminClient('SYNTHETIC-KEY',transport=transport,sleep=lambda _:None)
    with pytest.raises(GarminError) as exc:
        client.test_key()
    assert exc.value.status==404
    assert 'SYNTHETIC-KEY' not in str(exc.value)


def test_token_jwt_exp_parsed_as_expiry():
    exp=int(time.time())+3600
    def transport(method,url,headers):
        return 200,_jwt(exp).encode()
    client=GarminClient('SYNTHETIC-KEY',transport=transport,sleep=lambda _:None)
    before=time.monotonic()
    client.test_key()
    # exp 优先于 expires_in 兜底：TTL≈3600-60 余量
    assert before+3400 < client._expires < before+3600
    # 已过期 JWT：1s TTL 立即刷新，而不是持有死 token 一小时
    def expired(method,url,headers):
        return 200,_jwt(int(time.time())-100).encode()
    client=GarminClient('SYNTHETIC-KEY',transport=expired,sleep=lambda _:None)
    client.test_key()
    assert client._expires - time.monotonic() <= 1.5


def test_token_non_jwt_falls_back_to_24h():
    def transport(method,url,headers):
        return 200,b'PLAIN-TOKEN-ABC'
    client=GarminClient('SYNTHETIC-KEY',transport=transport,sleep=lambda _:None)
    before=time.monotonic()
    client.test_key()
    assert before+86000 < client._expires < before+86400


def test_token_jwt_parse_failure_falls_back_without_raising():
    # 三段点分但第二段不可解码 → 不抛错，回退 24h
    def transport(method,url,headers):
        return 200,b'a.!!!.c'
    client=GarminClient('SYNTHETIC-KEY',transport=transport,sleep=lambda _:None)
    before=time.monotonic()
    client.test_key()
    assert client._token=='a.!!!.c'
    assert before+86000 < client._expires < before+86400
    # exp 非数字 → 同样回退
    def transport2(method,url,headers):
        return 200,_jwt('soon').encode()
    client=GarminClient('SYNTHETIC-KEY',transport=transport2,sleep=lambda _:None)
    before=time.monotonic()
    client.test_key()
    assert before+86000 < client._expires < before+86400


def test_count_call_counts_fallback_post_and_retries():
    """预算契约：每次 HTTP 尝试计 1——官方 404＋legacy 回退 POST＋活动 GET＝3。"""
    counts=[]
    calls=[]
    def transport(method,url,headers):
        calls.append(url)
        if url.endswith('/personal-api-key/token'):
            return 404,b''
        if url.endswith('/personal-api-token'):
            return 200,b'{"access_token":"MOCK-TOKEN","expires_in":3600}'
        return 200,b'[]'
    client=GarminClient('SYNTHETIC-KEY',transport=transport,sleep=lambda _:None)
    client.set_count_call(lambda: counts.append(1))
    assert client.list_activities()==[]
    assert len(calls)==3 and len(counts)==3


def test_mock_live_encrypts_tests_before_save_sync_and_disconnect(web, tmp_path, caplog):
    c, uid, app = web
    secret='SYNTHETIC-LIVE-KEY-NOT-A-CREDENTIAL'
    calls=[]
    class MockClient:
        def __init__(self,key):
            assert key==secret
        def test_key(self): calls.append('test')
        def list_activities(self,**kwargs):
            calls.append('list')
            return [dict(activityId=10,startTimeGMT='2026-11-16 06:00:00',activityType={'typeKey':'running'},distance=5000,duration=1800)]
    app.config.update(GARMIN_LIVE_ENABLED=True,GARMIN_CLIENT_FACTORY=MockClient)
    # Keep all tests independent of the host's real OS keychain.
    import running.garmin_routes as routes
    from unittest.mock import patch
    with patch.object(KeyVault,'_master',lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA='):
        response=c.post('/api/running/garmin/connect',json={'mode':'live','key':secret,'expiry':(date.today()+timedelta(days=30)).isoformat()})
        assert response.status_code==200
        assert calls==['test']
        assert secret not in response.get_data(as_text=True)
        assert secret not in app.extensions['running_store'].path.read_bytes().decode('latin1')
        assert c.get('/api/running/garmin').json['status']=='active'
        assert c.post('/api/running/garmin/sync').json['added']==1
        assert c.post('/api/running/garmin/sync').json['added']==0
        assert c.get('/api/running/activities').json['activities'][0]['source']=='api'
        assert c.delete('/api/running/garmin').status_code==200
        assert c.get('/api/running/garmin').json['status']=='disconnected'
    assert secret not in caplog.text


def test_failed_token_never_saves_connection(web):
    c,uid,app=web
    class Refused:
        def __init__(self,key): pass
        def test_key(self): raise GarminError('echo SYNTHETIC-SECRET')
    app.config.update(GARMIN_LIVE_ENABLED=True,GARMIN_CLIENT_FACTORY=Refused)
    r=c.post('/api/running/garmin/connect',json={'mode':'live','key':'SYNTHETIC-SECRET','expiry':(date.today()+timedelta(days=1)).isoformat()})
    assert r.status_code==502
    assert 'SYNTHETIC-SECRET' not in r.get_data(as_text=True)
    assert c.get('/api/running/garmin').json['status']=='disconnected'


def test_client_401_refreshes_once_and_redirects_fail_closed():
    answers=[(200,b'FIRST-TOKEN'),(401,b''),(200,b'NEXT-TOKEN'),(200,b'[]')]
    c=GarminClient('SYNTHETIC-KEY',transport=lambda *args: answers.pop(0))
    assert c.list_activities()==[]
    c=GarminClient('SYNTHETIC-KEY',transport=lambda *args:(302,b'echo SYNTHETIC-KEY'))
    with pytest.raises(GarminError) as exc:c.test_key()
    assert exc.value.status==302
    assert 'SYNTHETIC-KEY' not in str(exc.value)


def test_live_disabled_and_bad_expiry_do_not_save(web):
    c,uid,app=web
    assert c.post('/api/running/garmin/connect',json={'mode':'live','key':'SYNTHETIC-KEY','expiry':(date.today()+timedelta(days=30)).isoformat()}).status_code==409
    for expiry in ['bad','2020-01-01',(date.today()+timedelta(days=367)).isoformat()]:
        assert c.post('/api/running/garmin/connect',json={'mode':'demo','expiry':expiry}).status_code==400
    assert c.get('/api/running/garmin').json['status']=='disconnected'


def test_garmin_page_served_without_demo_and_key_enabled(web):
    """切片⑧：真实 served 页面无演示 option、key 输入默认启用、live 为唯一模式文案。"""
    import re
    c, uid, app = web
    r = c.get('/garmin.html')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'value="demo"' not in html
    assert 'garminMode' not in html
    assert '演示模式请勿输入真实 key' not in html
    assert '演示（无凭证' not in html
    m = re.search(r'<input[^>]*id="garminKey"[^>]*>', html)
    assert m and 'disabled' not in m.group(0)
    assert '真实 key（需服务端显式启用）' in html
    assert '端点待真实 key 实测' in html and 'Fernet 加密保存' in html


def test_connect_mode_defaults_to_live_and_gate_unchanged(web):
    """UI 固定 mode='live'；即使省略 mode，后端默认 live 且门控不变（默认关→409，不保存）。"""
    c, uid, app = web
    expiry = (date.today()+timedelta(days=30)).isoformat()
    assert c.post('/api/running/garmin/connect',json={'key':'SYNTHETIC-KEY','expiry':expiry}).status_code==409
    assert c.post('/api/running/garmin/connect',json={'mode':'live','key':'SYNTHETIC-KEY','expiry':expiry}).status_code==409
    assert c.get('/api/running/garmin').json['status']=='disconnected'


def test_sync_pagination_page_limit_5(web, tmp_path):
    """round5 回归：列表分页页大小=5（limit=100 上游 500 实证 2026-11-27T19:52Z）。
    12 行活动 → 3 页（5+5+2）；每页 limit=5；start 递增 0,5,10；入库 12 行。"""
    c, uid, app = web
    secret = '***'
    list_calls = []

    class PagedClient:
        def __init__(self, key):
            assert key == secret
        def test_key(self):
            pass
        def list_activities(self, start=0, limit=100):
            list_calls.append((start, limit))
            all_rows = [
                dict(activityId=i, startTimeGMT='2026-11-%02d 06:00:00' % (10 + i),
                     activityType={'typeKey': 'running'}, distance=5000 + i * 100, duration=1800 + i * 10)
                for i in range(12)
            ]
            return all_rows[start:start + limit]

    app.config.update(GARMIN_LIVE_ENABLED=True, GARMIN_CLIENT_FACTORY=PagedClient)
    from unittest.mock import patch
    with patch.object(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA='):
        c.post('/api/running/garmin/connect', json={
            'mode': 'live', 'key': secret,
            'expiry': (date.today() + timedelta(days=30)).isoformat()})
        r = c.post('/api/running/garmin/sync')
        assert r.status_code == 200
        assert r.json['added'] == 12
        # 每页 limit=5（非 100）
        assert all(lim == 5 for _, lim in list_calls), \
            'page limit must be 5, got %s' % list_calls
        # 3 页：start=0,5,10
        assert [s for s, _ in list_calls] == [0, 5, 10], \
            'page starts must be [0,5,10], got %s' % list_calls
        assert len(list_calls) == 3


def test_sync_pagination_single_page_under_limit(web, tmp_path):
    """round5 回归：活动数 < 页大小 → 仅 1 页，不续页。"""
    c, uid, app = web
    secret = '***'
    list_calls = []

    class SmallClient:
        def __init__(self, key):
            assert key == secret
        def test_key(self):
            pass
        def list_activities(self, start=0, limit=100):
            list_calls.append((start, limit))
            all_rows = [
                dict(activityId=i, startTimeGMT='2026-11-%02d 06:00:00' % (10 + i),
                     activityType={'typeKey': 'running'}, distance=5000 + i * 100, duration=1800 + i * 10)
                for i in range(3)
            ]
            return all_rows[start:start + limit]

    app.config.update(GARMIN_LIVE_ENABLED=True, GARMIN_CLIENT_FACTORY=SmallClient)
    from unittest.mock import patch
    with patch.object(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA='):
        c.post('/api/running/garmin/connect', json={
            'mode': 'live', 'key': secret,
            'expiry': (date.today() + timedelta(days=30)).isoformat()})
        r = c.post('/api/running/garmin/sync')
        assert r.status_code == 200
        assert r.json['added'] == 3
        # 仅 1 页（3 < 5，不续页）
        assert len(list_calls) == 1
        assert list_calls[0] == (0, 5)
