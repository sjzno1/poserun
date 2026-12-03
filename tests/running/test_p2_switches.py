import pytest
from io import BytesIO
from test_track_map import gpx_bytes
from test_training_plan import _plan_payload
from running.preview import create_app


@pytest.mark.parametrize('key,flag,ad,read,page,writes', [
    ('zones','ZONES_ENABLED','zones_enabled','zones/thresholds','/activity-zones', [('post','zones/thresholds')]),
    ('track','TRACK_MAP_ENABLED','track_map_enabled','routes','/activity-track', [('post','routes')]),
    ('training_plan','TRAINING_PLAN_ENABLED','training_plan_enabled','plan',None,
     [('put','plan'),('post','plan/confirm'),('post','plan/undo')]),
])
def test_owner_display_and_api(tmp_path,monkeypatch,key,flag,ad,read,page,writes):
    monkeypatch.setenv(flag,'1')
    # r30：page cookie 收进 PAGE_PREF_OWNER_HINT_ENABLED 门（默认关），
    # 本测试验证 P2 开关的 owner opt-out 页面行为，需显式开启 cookie。
    monkeypatch.setenv('PAGE_PREF_OWNER_HINT_ENABLED','1')
    app=create_app(tmp_path)
    app.config['SAVED_ROUTES_ENABLED']=True
    api='/api/running/'
    def client(name):
        c=app.test_client()
        user,error=app.extensions['poserun_auth'].register_user(name,'Test-Run-89!','测试')
        assert not error
        token=app.extensions['poserun_auth'].create_token(user)
        return c,{'Authorization':'Bearer '+token}
    a,ah=client('switch_a'); b,bh=client('switch_b')
    pref=api+'modules/'+key
    imported=a.post(api+'activities/import',headers=ah,data={'file':(BytesIO(gpx_bytes()),'sample.gpx')})
    assert imported.status_code==201
    aid=imported.json['activity']['id']
    if key=='training_plan':
        assert a.put(api+'plan',headers=ah,json=_plan_payload()).status_code==201
    if key=='zones':
        assert a.post(api+read,headers=ah,json={'kind':'hr','boundaries':[120,140,160]}).status_code==201
    if key=='track':
        read=f'activities/{aid}/track'
        assert a.get(api+read,headers=ah).json['has_track']
    before=a.get(api+read,headers=ah); assert before.status_code==200
    assert a.get(api+'dashboard',headers=ah).json[ad]
    assert a.put(pref,headers=ah,json={'enabled':False}).status_code==200
    assert not a.get(api+'dashboard',headers=ah).json[ad]
    assert a.get(api+read,headers=ah).status_code==404
    if key in ('zones','track'):
        listing=a.get(api+'activities',headers=ah).json
        assert not listing[ad]
        if key=='track':
            assert 'has_track' not in listing['activities'][0]
            assert a.get(api+'routes',headers=ah).status_code==404
        else:
            for path in (f'activities/{aid}/zones','zones/trend'):
                assert a.get(api+path,headers=ah).status_code==404
    for method,url in writes:
        assert getattr(a,method)(api+url,headers=ah,json={}).status_code==404
    assert b.get(api+'dashboard',headers=bh).json[ad]
    if page:
        assert a.get(page).status_code==404 and b.get(page).status_code==200
        assert a.get(api+'dashboard').status_code==401  # hint never grants API access
    assert a.put(pref,headers=ah,json={'enabled':True}).status_code==200
    assert a.get(api+read,headers=ah).data==before.data
    app.config[flag]=False
    assert a.put(pref,headers=ah,json={'enabled':True}).status_code==404
    assert key not in a.get(api+'modules',headers=ah).json['modules']
    assert not a.get(api+'dashboard',headers=ah).json[ad]
    if page: assert a.get(page).status_code==404
    assert a.get(api+read,headers=ah).status_code==404