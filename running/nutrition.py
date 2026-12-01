"""P3 缺口批切片⑨ 长跑补给与饮水卡：确定性规则内容层。AGPL-3.0

内容基线（只读引用，零外部请求）：
- ACSM/AND/DC 联合立场声明 Nutrition and Athletic Performance.
  Med Sci Sports Exerc. 2016;48(3):543-568. DOI 10.1249/MSS.0000000000000852
- ACSM 立场声明 Exercise and Fluid Replacement.
  Med Sci Sports Exerc. 2007;39(2):377-390. PMID 17277604

红线（路线图⑨）：无个体汗率不推精确升数（只给范围与原则）；不做减重处方；
标过敏原；按时长/气候/习惯给选项；疼痛/不适提示停止并咨询专业人士，不建议加量。
不诊断、不开处方、无模型/LLM、无个体医疗建议。内容卡带引用/适用条件/复核版本。
"""
import copy
import re

REVIEW_VERSION = '2026-11-24.1'

# 过敏原代码 → 中文标签（确定性枚举；偏好排除按代码集合运算）
ALLERGEN_LABELS = {
    'gluten': '麸质', 'dairy': '乳', 'egg': '蛋', 'nuts': '坚果',
    'soy': '大豆', 'fish': '鱼', 'shellfish': '甲壳类', 'sesame': '芝麻',
}
DIET_PATTERNS = ('omnivore', 'vegetarian', 'vegan')
CLIMATE_HINTS = ('temperate', 'hot_humid', 'cold')
# 饮食倾向兼容序：vegan ⊂ vegetarian ⊂ omnivore（选项 diet 为最严兼容档）
_DIET_RANK = {'vegan': 0, 'vegetarian': 1, 'omnivore': 2}

REFERENCES = {
    'acsm-2016-nutrition': {
        'citation': 'American College of Sports Medicine, Academy of Nutrition and Dietetics, '
                    'Dietitians of Canada. Nutrition and Athletic Performance. '
                    'Med Sci Sports Exerc. 2016;48(3):543-568.',
        'doi': '10.1249/MSS.0000000000000852',
    },
    'acsm-2007-fluid': {
        'citation': 'American College of Sports Medicine. Exercise and Fluid Replacement. '
                    'Med Sci Sports Exerc. 2007;39(2):377-390.',
        'pmid': '17277604',
    },
}

STOP_NOTICE = ('如出现疼痛、胸闷、头晕、恶心等不适，立即停止运动并咨询医生或注册营养师，'
               '不要自行加量。本卡为一般性信息，不诊断、不开处方。')
DISCLAIMER = ('补给与饮水卡为确定性规则内容，参考 ACSM 运动营养与补液立场文件整理，'
              '面向健康成人耐力运动的一般性信息，不是个体化医疗建议，不诊断、不开处方。'
              '有慢性疾病、食物过敏或孕期等情况，请先咨询医生或注册营养师。')

# 食材→过敏原保守标注映射（燕麦按麸质交叉污染保守计；合规自检用）
_INGREDIENT_ALLERGEN_HINTS = {
    '牛奶': 'dairy', '奶酪': 'dairy', '酸奶': 'dairy',
    '鸡蛋': 'egg', '面包': 'gluten', '面条': 'gluten', '馒头': 'gluten', '燕麦': 'gluten',
    '豆腐': 'soy', '豆浆': 'soy', '花生': 'nuts', '坚果': 'nuts', '杏仁': 'nuts',
    '鱼': 'fish', '虾': 'shellfish', '芝麻': 'sesame',
}

_CARDS = [
    {
        'id': 'nutrition-pre', 'timing': 'pre', 'title': '跑前补给',
        'summary': '以熟悉的主食为主，低脂低纤维，按习惯份量；避免尝试新食物。',
        'applies_to': '适用于 ≥60 分钟长跑前 1–4 小时；时间越近份量越小。胃肠敏感者提前 2–4 小时并减量。',
        'references': ['acsm-2016-nutrition'],
        'options': [
            {'id': 'pre-rice-egg', 'name': '米饭配鸡蛋', 'items': ['米饭', '鸡蛋', '菠菜'],
             'allergens': ['egg'], 'diet': 'vegetarian',
             'guidance': '跑前 1–4 小时，熟悉份量，少油烹调，吃七八分饱。',
             'swaps': [{'name': '米饭配豆腐', 'allergens': ['soy'], 'diet': 'vegan',
                        'note': '回避蛋时替换'}]},
            {'id': 'pre-noodle', 'name': '清汤面条配少量瘦肉', 'items': ['面条', '猪瘦肉'],
             'allergens': ['gluten'], 'diet': 'omnivore',
             'guidance': '跑前 1–4 小时；小麦面条提供碳水，浇头清淡少油。',
             'swaps': [{'name': '米粉', 'allergens': [], 'diet': 'vegan',
                        'note': '回避麸质时替换'}]},
            {'id': 'pre-oat-banana', 'name': '燕麦粥配香蕉', 'items': ['燕麦', '香蕉'],
             'allergens': ['gluten'], 'diet': 'vegan',
             'guidance': '跑前 1–3 小时；燕麦按麸质交叉污染保守标注，麸质敏感者选无麸质认证燕麦或替换。',
             'swaps': [{'name': '白米粥配香蕉', 'allergens': [], 'diet': 'vegan',
                        'note': '回避麸质时替换'}]},
            {'id': 'pre-bread-honey', 'name': '面包配蜂蜜', 'items': ['面包', '蜂蜜'],
             'allergens': ['gluten'], 'diet': 'vegetarian',
             'guidance': '跑前 1–2 小时少量；时间紧张时的简便选项，避免高脂夹心。',
             'swaps': [{'name': '饭团', 'allergens': [], 'diet': 'vegan',
                        'note': '回避麸质时替换'}]},
        ],
    },
    {
        'id': 'nutrition-during', 'timing': 'during', 'title': '跑中补给',
        'summary': '≥60 分钟长跑按强度与时长给碳水选项；只用训练中试过的产品，小份多次。',
        'applies_to': '适用于 ≥60 分钟长跑；强度越高越倾向液体/凝胶形态。胃肠不适时减量并降速，不建议加量。',
        'references': ['acsm-2016-nutrition'],
        'options': [
            {'id': 'during-sports-drink', 'name': '运动饮料（碳水-电解质）', 'items': ['运动饮料'],
             'allergens': [], 'diet': 'vegan',
             'guidance': '≥60 分钟长跑小口频饮；大量出汗时选含电解质饮品，按渴感调整，不硬灌固定体积。',
             'swaps': [{'name': '稀释果汁加少量盐', 'allergens': [], 'diet': 'vegan',
                        'note': '无运动饮料时应急'}]},
            {'id': 'during-banana', 'name': '香蕉', 'items': ['香蕉'],
             'allergens': [], 'diet': 'vegan',
             'guidance': '≥60 分钟长跑分小段食用，充分咀嚼，配合饮水。',
             'swaps': [{'name': '葡萄干', 'allergens': [], 'diet': 'vegan',
                        'note': '更易携带'}]},
            {'id': 'during-gel', 'name': '能量胶', 'items': ['能量胶'],
             'allergens': [], 'diet': 'vegan',
             'guidance': '≥75–90 分钟或高强度时随水送服；只用训练中试过的产品，注意标签上的咖啡因与过敏原。',
             'swaps': [{'name': '果干（葡萄干、椰枣）', 'allergens': [], 'diet': 'vegan',
                        'note': '无能量胶时替换'}]},
            {'id': 'during-rice-ball', 'name': '小饭团', 'items': ['米饭', '海苔'],
             'allergens': [], 'diet': 'vegan',
             'guidance': '≥90 分钟超长跑选熟悉的固体碳水，小口咀嚼配水。',
             'swaps': [{'name': '白面包', 'allergens': ['gluten'], 'diet': 'vegan',
                        'note': '无饭团时替换'}]},
        ],
    },
    {
        'id': 'nutrition-post', 'timing': 'post', 'title': '跑后恢复',
        'summary': '跑后 30–60 分钟内碳水＋蛋白组合恢复餐；食材可替换，按过敏原与饮食倾向选择。',
        'applies_to': '适用于 ≥60 分钟长跑后；正餐延迟时先用简便组合过渡。恢复餐不是加餐处方，按日常饮食安排。',
        'references': ['acsm-2016-nutrition'],
        'options': [
            {'id': 'post-rice-tofu', 'name': '米饭配豆腐', 'items': ['米饭', '豆腐', '西兰花'],
             'allergens': ['soy'], 'diet': 'vegan',
             'guidance': '跑后 30–60 分钟碳水＋蛋白组合；豆腐为植物蛋白选项。',
             'swaps': [{'name': '米饭配鸡蛋', 'allergens': ['egg'], 'diet': 'vegetarian',
                        'note': '回避大豆时替换'}]},
            {'id': 'post-rice-egg', 'name': '米饭配鸡蛋', 'items': ['米饭', '鸡蛋', '番茄'],
             'allergens': ['egg'], 'diet': 'vegetarian',
             'guidance': '跑后 30–60 分钟；鸡蛋为熟悉蛋白来源，烹调全熟。',
             'swaps': [{'name': '米饭配豆腐', 'allergens': ['soy'], 'diet': 'vegan',
                        'note': '回避蛋时替换'}]},
            {'id': 'post-milk-oats', 'name': '牛奶燕麦配香蕉', 'items': ['牛奶', '燕麦', '香蕉'],
             'allergens': ['dairy', 'gluten'], 'diet': 'vegetarian',
             'guidance': '跑后 30–60 分钟简便恢复选项；乳糖不耐受者选无乳糖奶或豆浆替代。',
             'swaps': [{'name': '豆浆配白米粥和香蕉', 'allergens': ['soy'], 'diet': 'vegan',
                        'note': '回避乳时替换'}]},
            {'id': 'post-fish-rice', 'name': '米饭配鱼', 'items': ['米饭', '鱼', '青菜'],
             'allergens': ['fish'], 'diet': 'omnivore',
             'guidance': '跑后 1–2 小时恢复正餐；鱼肉提供蛋白，烹调全熟。',
             'swaps': [{'name': '米饭配鸡胸肉', 'allergens': [], 'diet': 'omnivore',
                        'note': '回避鱼时替换'}]},
        ],
    },
    {
        'id': 'nutrition-hydration', 'timing': 'hydration', 'title': '饮水卡',
        'summary': '按气候与时长给范围与原则，不给精确升数；按渴感与尿色自我监测，个体汗率差异大。',
        'applies_to': '适用于 ≥60 分钟长跑前后与途中；范围仅为一般参考，须按个体汗率、渴感与尿色调整。',
        'references': ['acsm-2007-fluid', 'acsm-2016-nutrition'],
        'options': [
            {'id': 'hydration-temperate', 'name': '温和气候原则', 'climate': 'temperate',
             'items': ['水', '含电解质饮品（大量出汗时）'], 'allergens': [], 'diet': 'vegan',
             'guidance': '温和气候 ≥60 分钟跑：跑前跑后与途中少量多次；途中按渴感在每小时约 400–800 毫升范围内调整，'
                         '不硬灌固定体积。',
             'note': '自我监测：尿色淡黄为水分充足；深黄量少提示补水；清亮量多可能过量，放缓。',
             'swaps': [{'name': '淡盐水', 'allergens': [], 'diet': 'vegan', 'note': '大量出汗时补充电解质'}]},
            {'id': 'hydration-hot-humid', 'name': '炎热潮湿气候原则', 'climate': 'hot_humid',
             'items': ['水', '含电解质饮品'], 'allergens': [], 'diet': 'vegan',
             'guidance': '炎热潮湿汗率高、蒸发慢：跑前预补水，途中少量频饮，在每小时约 400–800 毫升范围内偏上限并含电解质；'
                         '避免只大量喝白水。',
             'note': '出现头晕、恶心、寒战立即停止，到阴凉处求助。尿色与渴感同样适用。',
             'swaps': [{'name': '运动饮料', 'allergens': [], 'diet': 'vegan', 'note': '碳水＋电解质一体'}]},
            {'id': 'hydration-cold', 'name': '寒冷气候原则', 'climate': 'cold',
             'items': ['温水', '含电解质饮品（大量出汗时）'], 'allergens': [], 'diet': 'vegan',
             'guidance': '寒冷时渴感迟钝但呼吸与出汗仍失水：定时小口补，在每小时约 400–800 毫升范围内按出汗调整；'
                         '温水更舒适。',
             'note': '按尿色复核水分状态；衣物捂汗多时同样需要电解质。',
             'swaps': [{'name': '温淡盐水', 'allergens': [], 'diet': 'vegan', 'note': '出汗多时补充电解质'}]},
            {'id': 'hydration-general', 'name': '通用时机原则', 'climate': 'all',
             'items': ['水'], 'allergens': [], 'diet': 'vegan',
             'guidance': '<60 分钟跑通常白水即可；≥60 分钟结合碳水与电解质。跑前 2–4 小时约 400–600 毫升范围内按尿色调整；'
                         '跑后按出汗逐步补齐，不硬灌固定升数。',
             'note': '渴感与尿色是日常自我监测依据；有个体汗率数据时按其细化。',
             'swaps': [{'name': '含电解质饮品', 'allergens': [], 'diet': 'vegan', 'note': '长时间或大量出汗时'}]},
        ],
    },
]
for _card in _CARDS:
    _card['review_version'] = REVIEW_VERSION
    _card['stop_notice'] = STOP_NOTICE


def default_pref():
    """未设置偏好时的默认值（不建库行）。"""
    return {'allergens_exclude': [], 'diet_pattern': 'omnivore', 'climate_hint': 'temperate'}


def content_cards():
    """内置内容卡的深拷贝（调用方过滤/修改不污染只读基线）。"""
    return copy.deepcopy(_CARDS)


def _option_allowed(option, exclude, diet_rank):
    if set(option.get('allergens', [])) & exclude:
        return False
    return _DIET_RANK.get(option.get('diet', 'omnivore'), 2) <= diet_rank


def filter_cards(pref, *, compatible_swaps=False):
    """按本人偏好过滤选项与替换项。返回 (cards, excluded_count)。

    - 过敏原排除：主选项与替换项含排除代码即移除；
    - 饮食倾向：vegan ⊂ vegetarian ⊂ omnivore 兼容序；
    - 饮水卡：全部保留（原则性内容），climate_hint 匹配项置 climate_match 并排前；
    - 空选项卡保留并给 no_options_notice（不静默消失）。
    """
    exclude = set(pref.get('allergens_exclude') or [])
    diet_rank = _DIET_RANK.get(pref.get('diet_pattern', 'omnivore'), 2)
    cards = content_cards()
    excluded = 0
    for card in cards:
        if card['timing'] == 'hydration':
            for o in card['options']:
                o['climate_match'] = (o.get('climate') == pref.get('climate_hint'))
            card['options'].sort(key=lambda o: not o['climate_match'])
            continue
        kept = []
        alternatives = []
        for o in card['options']:
            if not _option_allowed(o, exclude, diet_rank):
                excluded += 1
                if compatible_swaps:
                    alternatives.extend(s for s in o['swaps'] if _option_allowed(s, exclude, diet_rank))
                continue
            o['swaps'] = [s for s in o['swaps'] if _option_allowed(s, exclude, diet_rank)]
            kept.append(o)
        card['options'] = kept
        visible = {item['name'] for o in kept for item in (o, *o['swaps'])}
        for swap in alternatives:
            if swap['name'] not in visible:
                card.setdefault('compatible_swaps', []).append({k: swap[k] for k in ('name', 'allergens', 'diet')})
                visible.add(swap['name'])
        if not kept and not card.get('compatible_swaps'):
            card['no_options_notice'] = '当前偏好下无可用选项：请调整偏好，或咨询医生/注册营养师获得个体化建议。'
    return cards, excluded


def validate_pref(payload, current=None):
    """校验并归一偏好写入。返回 (pref, error)；error 非 None 时拒绝落库。

    部分更新：与 current（现值或默认）合并；过敏原去重＋确定性排序。
    """
    base = dict(default_pref())
    if current:
        for k in base:
            if current.get(k) is not None:
                base[k] = current[k]
    if not isinstance(payload, dict):
        return None, '偏好须为 JSON 对象'
    if 'allergens_exclude' in payload:
        value = payload['allergens_exclude']
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            return None, 'allergens_exclude 须为过敏原代码列表'
        unknown = sorted(set(value) - set(ALLERGEN_LABELS))
        if unknown:
            return None, '未知过敏原代码: %s' % ', '.join(unknown)
        base['allergens_exclude'] = sorted(set(value))
    if 'diet_pattern' in payload:
        if payload['diet_pattern'] not in DIET_PATTERNS:
            return None, 'diet_pattern 须为 %s 之一' % '/'.join(DIET_PATTERNS)
        base['diet_pattern'] = payload['diet_pattern']
    if 'climate_hint' in payload:
        if payload['climate_hint'] not in CLIMATE_HINTS:
            return None, 'climate_hint 须为 %s 之一' % '/'.join(CLIMATE_HINTS)
        base['climate_hint'] = payload['climate_hint']
    return base, None


# ---------- 内容合规自检（确定性，独立于 UI/测试） ----------

_VOLUME = re.compile(r'(\d+(?:\.\d+)?)\s*(毫升|ml|mL|升|L)(?![A-Za-z])')
_WEIGHT_LOSS = re.compile(r'减重|减肥|减脂|瘦身')


def _text_fields(card):
    parts = [card.get('title', ''), card.get('summary', ''), card.get('applies_to', '')]
    for o in card.get('options', []):
        parts += [o.get('name', ''), o.get('guidance', ''), o.get('note', '')]
        parts += list(o.get('items', []))
        for s in o.get('swaps', []):
            parts += [s.get('name', ''), s.get('note', '')]
    return '\n'.join(str(p) for p in parts)


def compliance_issues(cards=None):
    """返回违规描述列表（空＝合规）。检查：精确体积处方/减重用语/过敏原漏标/
    引用与适用条件与复核版本缺失/字段结构。可传入变异卡用于自检非空转验证。"""
    cards = content_cards() if cards is None else cards
    issues = []
    for card in cards:
        cid = card.get('id', '?')
        for field in ('title', 'summary', 'applies_to', 'references', 'review_version', 'stop_notice'):
            if not card.get(field):
                issues.append('%s 缺字段 %s' % (cid, field))
        for rid in card.get('references', []):
            if rid not in REFERENCES:
                issues.append('%s 引用 %s 不可解析' % (cid, rid))
        text = _text_fields(card)
        for m in _VOLUME.finditer(text):
            pre, post = text[:m.start()], text[m.end():]
            in_range = (re.search(r'\d+(?:\.\d+)?\s*[–\-~至]\s*$', pre)
                        or re.match(r'\s*[–\-~至]\s*\d+', post))
            if not in_range:
                issues.append('%s 精确体积处方（无个体汗率不推精确升数）: %s' % (cid, m.group(0)))
        if _WEIGHT_LOSS.search(text):
            issues.append('%s 含减重处方用语' % cid)
        for o in card.get('options', []):
            if not isinstance(o.get('allergens'), list) or not set(o['allergens']) <= set(ALLERGEN_LABELS):
                issues.append('%s 选项 %s 过敏原字段非法' % (cid, o.get('id')))
            if o.get('diet') not in DIET_PATTERNS:
                issues.append('%s 选项 %s diet 非法' % (cid, o.get('id')))
            names = list(o.get('items', [])) + [s.get('name', '') for s in o.get('swaps', [])]
            tagged = set(o.get('allergens', []))
            for s in o.get('swaps', []):
                tagged |= set(s.get('allergens', []))
            for name in names:
                for keyword, code in _INGREDIENT_ALLERGEN_HINTS.items():
                    if keyword in name and code not in tagged:
                        issues.append('%s 含 %s 漏标过敏原 %s' % (cid, name, code))
    return issues