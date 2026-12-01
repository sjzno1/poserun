import pytest
from flask import Flask, g, request
from running import register_running


@pytest.mark.parametrize('module,flag,entry', [('export', 'EXPORT_ENABLED', 'dashboard'),
                                               ('share_card', 'SHARE_CARD_ENABLED', 'activities'),
                                               ('nutrition', 'NUTRITION_ENABLED', 'dashboard'),
                                               ('video_library', 'VIDEO_LIBRARY_ENABLED', 'dashboard')])
def test_owner_module_lifecycle(tmp_path, monkeypatch, module, flag, entry):
    monkeypatch.delenv(flag, raising=False)
    app = Flask(__name__)
    store = register_running(app, tmp_path)
    app.config['MANUAL_ENTRY_ENABLED'] = True

    @app.before_request
    def owner():
        if request.headers.get('Owner'):
            g.current_user = {'id': int(request.headers['Owner'])}

    client = app.test_client()
    api = '/api/running/'
    a, b = {'Owner': '1'}, {'Owner': '2'}
    pref = api + 'modules/' + module
    def put(enabled):
        return client.put(pref, headers=a, json={'enabled': enabled})
    def visible(headers):
        return client.get(api + entry, headers=headers).json[module + '_enabled']

    assert client.get(api + 'modules').status_code == 401
    created = client.post(api + 'activities', headers=a, json={'start_time': '2026-11-23T23:30:00Z',
                          'distance_km': 10, 'duration_min': 50})
    assert created.status_code == 201
    aid = created.json['activity']['id']
    source = store.activity(1, aid)
    assert module not in client.get(api + 'modules', headers=a).json['modules']
    assert not visible(a) and put(True).status_code == 404
    if module == 'export':
        url = api + 'export?format=csv'
    elif module == 'share_card':
        url = api + f'activities/{aid}/share-card'
    elif module == 'nutrition':
        url = api + 'nutrition'
    else:
        url = api + 'videos'
    assert client.get(url, headers=a).status_code == 404
    app.config[flag] = True
    assert visible(a) and visible(b)
    before = client.get(url, headers=a)
    assert before.status_code == 200
    assert put('false').status_code == 400
    assert put(False).status_code == 200
    assert not visible(a) and visible(b)
    assert client.get(url, headers=a).status_code == 404
    assert store.activity(1, aid) == source
    assert client.get(api + 'modules', headers=a).json['modules'][module] is False
    assert put(True).status_code == 200 and visible(a)
    restored = client.get(url, headers=a)
    assert restored.status_code == 200 and restored.data == before.data
    app.config[flag] = False
    assert not visible(a) and put(True).status_code == 404
    assert client.get(url, headers=a).status_code == 404
