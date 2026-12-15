"""P3 缺口批切片⑨ 长跑补给与饮水卡 契约测试（TDD red）。AGPL-3.0

覆盖：确定性内容卡结构（跑前/跑中/跑后/饮水四时机齐全）、引用真实存在
（ACSM 2016 DOI 10.1249/MSS.0000000000000852 / ACSM 2007 PMID 17277604）、
内容合规（无精确升数处方/无减重处方/过敏原标注完整/引用与适用条件与复核版本齐全）、
本人偏好过滤（过敏原排除/饮食倾向/替换项同步过滤/气候匹配）、偏好校验与持久化、
旗标关 404 零行为变化、匿名 401、跨用户隔离、schema v13 additive 迁移与回滚无损。
全程离线：零真实网络、零生产接触、无模型/LLM。
"""
import copy
import json
import re
import sqlite3

import pytest
from flask import Flask, g

from running import register_running
from running.running_store import RunningStore, SCHEMA_VERSION
from running.nutrition import (
    ALLERGEN_LABELS, CLIMATE_HINTS, DIET_PATTERNS, REFERENCES, REVIEW_VERSION,
    compliance_issues, content_cards, default_pref, filter_cards, validate_pref,
)

# ---------- 独立期望值（known-good literals，不复用实现逻辑） ----------

TIMINGS = {'pre', 'during', 'post', 'hydration'}
KNOWN_ALLERGENS = {'gluten', 'dairy', 'egg', 'nuts', 'soy', 'fish', 'shellfish', 'sesame'}
KNOWN_DIETS = {'omnivore', 'vegetarian', 'vegan'}

# 独立体积扫描器：任何「数字+体积单位」必须处于范围表达式（A–B 毫升/升）中，
# 单独数值处方（如「喝 500 毫升」）即违规。与实现内置检查器相互独立。
VOL = re.compile(r'(\d+(?:\.\d+)?)\s*(毫升|ml|mL|升|L)(?![A-Za-z])')


def exact_volume_hits(text):
    hits = []
    for m in VOL.finditer(text):
        pre, post = text[:m.start()], text[m.end():]
        in_range = (re.search(r'\d+(?:\.\d+)?\s*[–\-~至]\s*$', pre)
                    or re.match(r'\s*[–\-~至]\s*\d+', post))
        if not in_range:
            hits.append(m.group(0))
    return hits


def all_text(card):
    """卡片内全部面向用户的文本字段（供独立合规扫描）。"""
    parts = [card.get('title', ''), card.get('summary', ''), card.get('applies_to', '')]
    for o in card.get('options', []):
        parts += [o.get('name', ''), o.get('guidance', ''), o.get('note', '')]
        parts += list(o.get('items', []))
        for s in o.get('swaps', []):
            parts += [s.get('name', ''), s.get('note', '')]
    return '\n'.join(str(p) for p in parts)


# 独立过敏原标注期望：含这些食材的选项必须带对应标签（保守标注，燕麦按麸质交叉污染计）。
EXPECTED_LABELS = {'牛奶': 'dairy', '鸡蛋': 'egg', '面包': 'gluten', '面条': 'gluten',
                   '燕麦': 'gluten', '豆腐': 'soy', '豆浆': 'soy', '鱼': 'fish'}


# ---------- 内容数据层：结构 ----------

def test_content_four_timings_and_card_fields():
    cards = content_cards()
    assert {c['timing'] for c in cards} == TIMINGS, '跑前/跑中/跑后/饮水四时机齐全'
    assert len(cards) == 4
    for c in cards:
        for field in ('id', 'timing', 'title', 'summary', 'applies_to', 'options',
                      'references', 'review_version', 'stop_notice'):
            assert c.get(field), f"{c.get('id')} 缺字段 {field}"
        assert c['review_version'] == REVIEW_VERSION
        assert c['references'], '每卡必须带引用'
        for rid in c['references']:
            assert rid in REFERENCES, f'引用 id {rid} 必须可解析'
        assert '停止' in c['stop_notice'] and '咨询' in c['stop_notice'], '停止/咨询提示'
        assert len(c['options']) >= 3, '每时机至少三个可选项'


def test_references_are_real_acsm_citations():
    ids = set(REFERENCES)
    assert 'acsm-2016-nutrition' in ids and 'acsm-2007-fluid' in ids
    assert REFERENCES['acsm-2016-nutrition']['doi'] == '10.1249/MSS.0000000000000852'
    assert REFERENCES['acsm-2007-fluid']['pmid'] == '17277604'
    for ref in REFERENCES.values():
        assert ref.get('citation'), '引用须有完整文献题录'


def test_option_fields_allergens_diet_swaps():
    for c in content_cards():
        for o in c['options']:
            for field in ('id', 'name', 'items', 'allergens', 'diet', 'swaps', 'guidance'):
                assert field in o, f"{o.get('id')} 缺字段 {field}"
            assert isinstance(o['allergens'], list)
            assert set(o['allergens']) <= KNOWN_ALLERGENS
            assert o['diet'] in KNOWN_DIETS
            assert o['items'], '选项须列食材'
            assert o['swaps'], '每项须给可替换选项'
            for s in o['swaps']:
                assert s.get('name') and isinstance(s.get('allergens'), list)
                assert set(s['allergens']) <= KNOWN_ALLERGENS
                assert s.get('diet') in KNOWN_DIETS


def test_post_recovery_meal_rice_tofu_and_rice_egg_examples():
    post = next(c for c in content_cards() if c['timing'] == 'post')
    item_sets = [set(o['items']) for o in post['options']]
    assert any({'米饭', '豆腐'} <= s for s in item_sets), '跑后恢复餐例：米饭配豆腐'
    assert any({'米饭', '鸡蛋'} <= s for s in item_sets), '跑后恢复餐例：米饭配鸡蛋'


def test_hydration_covers_three_climates_with_principles():
    hyd = next(c for c in content_cards() if c['timing'] == 'hydration')
    climates = {o.get('climate') for o in hyd['options']}
    assert {'temperate', 'hot_humid', 'cold'} <= climates
    text = all_text(hyd)
    assert '渴感' in text and '尿色' in text, '饮水卡须提示按渴感与尿色自我监测'


def test_content_compliance_no_exact_volume_no_weight_loss():
    for c in content_cards():
        text = all_text(c)
        assert exact_volume_hits(text) == [], f"{c['id']} 含精确体积处方: {exact_volume_hits(text)}"
        assert not re.search(r'减重|减肥|减脂|瘦身', text), f"{c['id']} 含减重处方用语"


def test_allergen_labeling_complete_independent():
    for c in content_cards():
        for o in c['options']:
            for item in o['items']:
                for keyword, code in EXPECTED_LABELS.items():
                    if keyword in item:
                        assert code in o['allergens'], f"{o['name']} 含 {item} 须标 {code}"
            for s in o['swaps']:
                for keyword, code in EXPECTED_LABELS.items():
                    if keyword in s['name']:
                        assert code in s['allergens'], f"替换项 {s['name']} 须标 {code}"


def test_builtin_compliance_checker_passes_and_is_not_vacuous():
    assert compliance_issues() == []
    # 注入违规必须被检出（证明检查器非空转）
    cards = content_cards()
    bad = copy.deepcopy(cards)
    bad[0]['options'][0]['guidance'] += '，跑前喝 500 毫升水。'
    assert any('volume' in i or '体积' in i or '升数' in i for i in compliance_issues(bad))
    bad2 = copy.deepcopy(cards)
    bad2[0]['summary'] += '帮助减重。'
    assert compliance_issues(bad2), '减重用语须被检出'
    bad3 = copy.deepcopy(cards)
    for o in bad3[0]['options']:
        if any('鸡蛋' in i for i in o['items']):
            o['allergens'] = [a for a in o['allergens'] if a != 'egg']
            break
    assert compliance_issues(bad3), '过敏原漏标须被检出'
    bad4 = copy.deepcopy(cards)
    bad4[0]['references'] = []
    assert compliance_issues(bad4), '缺引用须被检出'


# ---------- 内容数据层：偏好过滤 ----------

def test_filter_allergen_exclusion_removes_options_and_swaps():
    pref = dict(default_pref(), allergens_exclude=['gluten', 'dairy'])
    cards, excluded = filter_cards(pref)
    assert excluded > 0
    for c in cards:
        for o in c['options']:
            assert not (set(o['allergens']) & {'gluten', 'dairy'}), '主选项须排除过敏原'
            for s in o['swaps']:
                assert not (set(s['allergens']) & {'gluten', 'dairy'}), '替换项同步过滤'
    base_cards, base_excluded = filter_cards(default_pref())
    assert base_excluded == 0
    n_base = sum(len(c['options']) for c in base_cards if c['timing'] != 'hydration')
    n_filt = sum(len(c['options']) for c in cards if c['timing'] != 'hydration')
    assert excluded == n_base - n_filt, '排除计数＝实际减少的主选项数'


def test_filter_diet_pattern_vegan_and_vegetarian():
    vegan_cards, _ = filter_cards(dict(default_pref(), diet_pattern='vegan'))
    for c in vegan_cards:
        for o in c['options']:
            assert o['diet'] == 'vegan', 'vegan 偏好只留纯素选项'
            for s in o['swaps']:
                assert s['diet'] == 'vegan'
    veg_cards, _ = filter_cards(dict(default_pref(), diet_pattern='vegetarian'))
    for c in veg_cards:
        for o in c['options']:
            assert o['diet'] in ('vegan', 'vegetarian')
    n_veg = sum(len(c['options']) for c in veg_cards)
    n_vegan = sum(len(c['options']) for c in vegan_cards)
    assert n_veg >= n_vegan, '素食可用选项不少于纯素'


def test_filter_climate_match_and_empty_card_notice():
    cards, _ = filter_cards(dict(default_pref(), climate_hint='hot_humid'))
    hyd = next(c for c in cards if c['timing'] == 'hydration')
    matched = [o for o in hyd['options'] if o.get('climate_match')]
    assert matched and all(o['climate'] == 'hot_humid' for o in matched)
    assert hyd['options'][0].get('climate_match'), '匹配气候选项排前'
    # 排除到空卡：卡仍在，带提示，不静默消失
    all_codes = sorted(ALLERGEN_LABELS)
    empty_cards, _ = filter_cards(dict(default_pref(), allergens_exclude=all_codes,
                                       diet_pattern='vegan'))
    for c in empty_cards:
        if c['timing'] == 'hydration':
            continue
        if not c['options']:
            assert c.get('no_options_notice'), '空选项卡须给调整偏好/咨询提示'


def test_validate_pref_normalizes_and_rejects():
    pref, err = validate_pref({'allergens_exclude': ['soy', 'gluten', 'soy'],
                               'diet_pattern': 'vegan', 'climate_hint': 'cold'})
    assert err is None
    assert pref['allergens_exclude'] == ['gluten', 'soy'], '去重＋确定性排序'
    assert pref['diet_pattern'] == 'vegan' and pref['climate_hint'] == 'cold'
    for bad in ({'allergens_exclude': ['peanut']},        # 未知过敏原代码
                {'allergens_exclude': 'gluten'},           # 非列表
                {'diet_pattern': 'keto'},                  # 未知饮食倾向
                {'climate_hint': 'mars'},                  # 未知气候
                {'diet_pattern': 3}):
        _, err = validate_pref(bad)
        assert err, f'应拒绝 {bad}'
    # 部分更新：与现值合并
    cur = dict(default_pref(), diet_pattern='vegan')
    pref, err = validate_pref({'allergens_exclude': ['egg']}, current=cur)
    assert err is None and pref['diet_pattern'] == 'vegan' and pref['allergens_exclude'] == ['egg']


# ---------- schema v13：additive 迁移与回滚无损 ----------

def test_schema_v13_nutrition_pref_table(tmp_path):
    assert SCHEMA_VERSION == 20
    store = RunningStore(tmp_path / 'running.db')
    with store.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        cols = {r[1] for r in conn.execute('PRAGMA table_info(nutrition_pref)')}
    assert {'user_id', 'allergens_exclude', 'diet_pattern', 'climate_hint', 'updated_at'} <= cols


def test_migration_from_v12_preserves_data(tmp_path):
    path = tmp_path / 'running.db'
    store = RunningStore(path)
    store.add(1, {'start_time': '2026-11-20T06:00:00+00:00', 'sport': 'run',
                  'distance_m': 10000, 'duration_s': 3600, 'source': 'manual'})
    # 模拟 v12 旧库：重置版本并移除新表（旧代码不认识 nutrition_pref）
    with store.conn() as conn:
        conn.execute('DROP TABLE nutrition_pref')
        conn.execute('PRAGMA user_version=12')
    store2 = RunningStore(path)
    with store2.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        assert conn.execute('SELECT COUNT(*) FROM activities').fetchone()[0] == 1
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='nutrition_pref'").fetchone(), '新表幂等补建'


def test_rollback_reset_version_keeps_pref_rows(tmp_path):
    path = tmp_path / 'running.db'
    store = RunningStore(path)
    store.set_nutrition_pref(1, ['gluten'], 'vegan', 'hot_humid')
    # 回滚演练：旧代码仅重置 user_version（不 DROP）；新表留存无害
    with store.conn() as conn:
        conn.execute('PRAGMA user_version=12')
    store2 = RunningStore(path)   # 重新打开：幂等迁移回 v13，数据无损
    assert store2.nutrition_pref(1)['allergens_exclude'] == ['gluten']
    assert store2.nutrition_pref(1)['diet_pattern'] == 'vegan'
    with store2.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION


def test_pref_crud_defaults_isolation_upsert(tmp_path):
    store = RunningStore(tmp_path / 'running.db')
    p = store.nutrition_pref(1)
    assert p == dict(default_pref(), updated_at=None), '未设置 → 默认值'
    with store.conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM nutrition_pref').fetchone()[0] == 0, '读不建行'
    store.set_nutrition_pref(1, ['soy'], 'vegetarian', 'cold')
    store.set_nutrition_pref(1, ['soy', 'egg'], 'vegetarian', 'cold')
    with store.conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM nutrition_pref WHERE user_id=1').fetchone()[0] == 1
    assert store.nutrition_pref(1)['allergens_exclude'] == ['egg', 'soy']
    assert store.nutrition_pref(1)['updated_at']
    assert store.nutrition_pref(2) == dict(default_pref(), updated_at=None), '用户间隔离'


# ---------- API：旗标门控 / 鉴权 / 偏好 / 隔离 ----------

@pytest.fixture()
def env(tmp_path):
    app = Flask(__name__, static_folder='../../static', static_url_path='')
    app.config['TESTING'] = True
    uid = [None]

    @app.before_request
    def user():
        if uid[0] is not None:
            g.current_user = {'id': uid[0]}

    register_running(app, data_dir=tmp_path / 'data')
    app._test_uid = uid
    return app, RunningStore((tmp_path / 'data') / 'running.db')


def _login(app, uid):
    app._test_uid[0] = uid
    return app.test_client()


def test_flag_default_off_zero_behavior(env):
    app, _ = env
    assert app.config['NUTRITION_ENABLED'] is False
    c = _login(app, 1)
    assert c.get('/nutrition').status_code == 404, '旗标关＝页面 404'
    assert c.get('/api/running/nutrition').status_code == 404
    assert c.get('/api/running/nutrition/pref').status_code == 404
    assert c.put('/api/running/nutrition/pref', json={}).status_code == 404
    assert c.get('/api/running/dashboard').get_json()['nutrition_enabled'] is False
    # 其他功能不受影响（零行为变化）
    assert c.get('/api/running/activities').status_code == 200
    assert c.get('/api/running/dashboard').status_code == 200


def test_compatible_swaps_gate_and_diet_allergen_filter(env):
    app, _ = env
    client = _login(app, 1)
    url = '/api/running/nutrition'
    assert app.config['NUTRITION_COMPATIBLE_SWAPS_ENABLED'] is False
    app.config['NUTRITION_ENABLED'] = True
    assert client.put(url + '/pref', json={'allergens_exclude': ['soy', 'gluten'], 'diet_pattern': 'vegan'}).status_code == 200
    old = client.get(url).get_json()
    assert all('compatible_swaps' not in c for c in old['cards'])
    app.config['NUTRITION_COMPATIBLE_SWAPS_ENABLED'] = True
    new = client.get(url).get_json()
    pre = next(c for c in new['cards'] if c['timing'] == 'pre')
    assert pre['options'] == [] and 'no_options_notice' not in pre
    assert pre['compatible_swaps'] == [dict(name=name, allergens=[], diet='vegan')
                                       for name in ('米粉', '白米粥配香蕉', '饭团')]
    post = next(c for c in new['cards'] if c['timing'] == 'post')
    assert 'compatible_swaps' not in post and post['no_options_notice']
    assert new['excluded_options'] == old['excluded_options']
    app.config['NUTRITION_COMPATIBLE_SWAPS_ENABLED'] = False
    assert client.get(url).get_json() == old
    app.config.update(NUTRITION_ENABLED=False, NUTRITION_COMPATIBLE_SWAPS_ENABLED=True)
    assert client.get(url).status_code == 404


def test_anonymous_nutrition_401(env):
    app, _ = env
    app.config['NUTRITION_ENABLED'] = True
    c = app.test_client()
    assert c.get('/api/running/nutrition').status_code == 401
    assert c.get('/api/running/nutrition/pref').status_code == 401
    assert c.put('/api/running/nutrition/pref', json={}).status_code == 401


def test_cards_endpoint_structure_and_pref_filter(env):
    app, _ = env
    app.config['NUTRITION_ENABLED'] = True
    c = _login(app, 1)
    r = c.get('/api/running/nutrition')
    assert r.status_code == 200
    j = r.get_json()
    assert j['enabled'] is True
    assert {x['timing'] for x in j['cards']} == TIMINGS
    assert j['pref'] == dict(default_pref(), updated_at=None)
    assert j['excluded_options'] == 0
    assert j['allergen_labels'] == ALLERGEN_LABELS
    assert set(j['references']) == set(REFERENCES)
    assert j['review_version'] == REVIEW_VERSION and j['disclaimer']
    # 设置偏好后过滤生效
    assert c.put('/api/running/nutrition/pref',
                 json={'allergens_exclude': ['gluten'], 'diet_pattern': 'vegan'}).status_code == 200
    j2 = c.get('/api/running/nutrition').get_json()
    assert j2['excluded_options'] > 0
    for card in j2['cards']:
        for o in card['options']:
            assert 'gluten' not in o['allergens'] and o['diet'] == 'vegan'
    assert j2['pref']['allergens_exclude'] == ['gluten']


def test_pref_get_put_validation_and_persistence(env):
    app, store = env
    app.config['NUTRITION_ENABLED'] = True
    c = _login(app, 1)
    assert c.get('/api/running/nutrition/pref').get_json()['pref'] == dict(default_pref(), updated_at=None)
    for bad in ({'allergens_exclude': ['peanut']}, {'diet_pattern': 'keto'},
                {'climate_hint': 'mars'}, {'allergens_exclude': 'gluten'}):
        r = c.put('/api/running/nutrition/pref', json=bad)
        assert r.status_code == 400, f'应 400: {bad}'
        assert r.get_json().get('error')
    assert store.nutrition_pref(1)['updated_at'] is None, '400 不得落库'
    r = c.put('/api/running/nutrition/pref', json={'climate_hint': 'hot_humid'})
    assert r.status_code == 200
    assert r.get_json()['pref']['climate_hint'] == 'hot_humid'
    assert store.nutrition_pref(1)['climate_hint'] == 'hot_humid'
    # 部分更新保留既有字段
    c.put('/api/running/nutrition/pref', json={'allergens_exclude': ['egg']})
    p = c.get('/api/running/nutrition/pref').get_json()['pref']
    assert p['climate_hint'] == 'hot_humid' and p['allergens_exclude'] == ['egg']


def test_cross_user_pref_isolation(env):
    app, store = env
    app.config['NUTRITION_ENABLED'] = True
    # 夹具 uid 为应用级单值：每次请求前显式切换身份，避免双客户端互相覆盖
    _login(app, 1).put('/api/running/nutrition/pref',
                       json={'allergens_exclude': ['gluten', 'dairy'], 'diet_pattern': 'vegan'})
    # B 的偏好不受 A 影响
    assert _login(app, 2).get('/api/running/nutrition/pref').get_json()['pref'] == dict(default_pref(), updated_at=None)
    jb = _login(app, 2).get('/api/running/nutrition').get_json()
    assert jb['excluded_options'] == 0
    assert any('gluten' in o['allergens'] for card in jb['cards'] for o in card['options'])
    ja = _login(app, 1).get('/api/running/nutrition').get_json()
    assert ja['excluded_options'] > 0
    assert all('gluten' not in o['allergens'] and 'dairy' not in o['allergens']
               for card in ja['cards'] for o in card['options'])
    # B 写入不覆盖 A
    _login(app, 2).put('/api/running/nutrition/pref', json={'diet_pattern': 'vegetarian'})
    assert store.nutrition_pref(1)['diet_pattern'] == 'vegan'
    assert store.nutrition_pref(2)['diet_pattern'] == 'vegetarian'