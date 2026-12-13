"""能力面真话（r46）：把「设计口径」与「本实例运行态」拆成两层。

``release_info.CAPABILITIES`` 是**发行声明**（设计默认值/门控口径），它在旗标打开后
依旧写 ``gated-default-off``——历史上现网真相只能靠 docker inspect env 差集得知。
本模块把那层做成端点内可读的**运行态视图**，输入只有两处代码，绝不手抄清单：

1. 产品源码里所有 ``os.environ`` 读取点（AST 扫描）→ 开关清单：变量名、判定字面量、
   默认值、极性（``*_DISABLED`` 类置 1＝关停）。
2. ``release_info.py`` 的 ``CAPABILITIES`` 声明块**及其紧邻注释**→ 能力↔开关的对应关系；
   注释里出现的变量名必须能在 1 的清单里命中，否则视为失真（测试守卫）。

解析优先级（可自愈：新开关改名后注释命中不了就会红）：
  a. 名称亲和（能力词 ⊆ 变量词）唯一命中；
  b. 名称亲和多命中 → 与注释候选取交集；仍多命中 → 取额外词最少者（最贴近能力名）；
  c. 注释首个命中变量（约定：注释先写本能力的门，再写旁及的其它旗标）；
  d. 落空 → ``unresolved``（``gated-*`` 能力落空即为错误，由测试拦下）。

安全：只输出布尔与变量名，绝不输出任何非开关环境变量的值。

健壮（r48，根因见 r47 票 A 镜像级 500）：扫描面只认真源码——``._*``（macOS AppleDouble）、
``__MACOSX/``、``.DS_Store`` 一律跳过；真读不出来的文件（非 UTF-8／IO 错）按「该文件的开关
不存在」处理，对应能力落 ``unresolved``／``n/a``（＝unknown）。只读健康面不许因一个杂散文件 500。
"""
import ast
import os
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
# 产品源码面（不含 tests/tools/docs：测试里的旗标不是生产能力）。
SCAN_TARGETS = ('*.py', 'running/*.py', 'calibration/*.py')
# 扫描垃圾名单：macOS AppleDouble 资源叉（生产镜像基底遗留 284 个 `._*`，其中 89 个
# `._*.py` 会被 `*.py` glob 命中，头 16 字节是 "Mac OS X" 而非 UTF-8 源码）、`__MACOSX/`
# 归档目录、`.DS_Store`。它们不是产品源码；把它们当源码读就是 r47 票 A 的 /api/health 500。
_JUNK_DIR_NAMES = frozenset({'__MACOSX'})
_JUNK_FILE_NAMES = frozenset({'.DS_Store'})


def is_scannable(path):
    """路径是否算产品源码：垃圾名一律排除（非文件由调用侧判）。"""
    name = path.name
    if name.startswith('._') or name in _JUNK_FILE_NAMES:
        return False
    return not (_JUNK_DIR_NAMES & set(path.parts[:-1]))


def source_files(root=None):
    """扫描面上的源码文件（垃圾名已剔除），去重按序返回。

    产品代码与门测试**共用**本函数：r47 的镜像级门红有一半来自测试侧自己 glob＋裸读，
    只修一处必然漏一处。
    """
    root = Path(root) if root else REPO_ROOT
    found = {p for pattern in SCAN_TARGETS for p in root.glob(pattern)
             if is_scannable(p) and p.is_file()}
    return sorted(found)


def read_source(path):
    """读源码文本；不可读返回 None。

    兜底必须含 ``UnicodeDecodeError``（它不是 ``OSError`` 子类，``read_text`` 直接抛出），
    否则一个杂散文件就能打穿只读健康面。「文件不可读」＝该文件的开关进不了清单，
    视图侧落 ``unresolved``／``n/a``（＝unknown），端点绝不 500。
    """
    try:
        return path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return None
# 环境读取函数的 unparse 形态；setdefault 亦计（语义同上：读默认）。
_ENV_READERS = ('os.environ.get', 'os.getenv', 'os.environ.setdefault')
# 通用后缀/前缀词，参与「额外词最少」择近时不计权。
_GENERIC_TOKENS = frozenset({'ENABLED', 'DISABLED', 'FLAG', 'POSERUN'})
_ON_LITERAL = '1'
_MISSING = object()
# 红线：凭证类变量名永不作为「开关」进入视图（即便源码拿它和字面量比过）。
_CREDENTIAL_NAME_RE = re.compile(r'(SECRET|PASSWORD|PASSPHRASE|TOKEN|_KEY$|KEY_|CREDENTIAL|COOKIE)')
_TOKEN_RE = re.compile(r'\b[A-Z][A-Z0-9_]{2,}\b')
_CAP_KEY_RE = re.compile(r"""^\s*['"]([A-Za-z0-9_]+)['"]\s*:""")


def _tokens(name):
    return {t for t in name.upper().split('_') if t}


def _env_name(node, consts):
    """env 读取节点 → (变量名, 默认值字面量或 _MISSING)；非读取节点返回 None。"""
    MISSING = _MISSING
    if isinstance(node, ast.Call):
        try:
            func = ast.unparse(node.func)
        except Exception:  # pragma: no cover - unparse 只在异常语法下失败
            return None
        if func not in _ENV_READERS or not node.args:
            return None
        key, default = node.args[0], (node.args[1] if len(node.args) > 1 else MISSING)
    elif isinstance(node, ast.Subscript) and _is_environ(node.value):
        key, default = node.slice, MISSING
        if isinstance(key, ast.Slice):  # pragma: no cover
            return None
    else:
        return None
    if isinstance(key, ast.Constant) and isinstance(key.value, str):
        name = key.value
    elif isinstance(key, ast.Name) and key.id in consts:
        name = consts[key.id]
        if not isinstance(name, str):
            return None
    else:
        return None
    default_value = default if isinstance(default, ast.Constant) else MISSING
    return name, (default_value.value if default_value is not MISSING else MISSING)


def _is_environ(node):
    try:
        return ast.unparse(node) in ('os.environ', 'os.getenv', 'environ')
    except Exception:  # pragma: no cover
        return False


def _literal_set(node, consts):
    """比较右值 → 字面量集合（支持常量元组/集合、元组字面量、单字面量）。"""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return {e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
    if isinstance(node, ast.Name) and node.id in consts:
        value = consts[node.id]
        if isinstance(value, (tuple, list, set, frozenset)):
            return {e for e in value if isinstance(e, str)}
    return set()


def _module_consts(tree):
    """模块级 ``NAME = <str | str 序列>`` 常量表（解析间接引用与取值域）。"""
    consts = {}
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        value = None
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            value = node.value.value
        elif isinstance(node.value, (ast.Tuple, ast.List, ast.Set)):
            value = tuple(e.value for e in node.value.elts
                          if isinstance(e, ast.Constant) and isinstance(e.value, str))
        if isinstance(value, (str, tuple)):
            for target in targets:
                if isinstance(target, ast.Name):
                    consts[target.id] = value
    return consts


def scan_switches(root=None):
    """扫描产品源码 → ``{env 名: 开关元信息}``。

    开关判定：同一比较式里 env 读取与字面量相比（``== '1'``／``in POLICIES``）。
    只比默认值、从不参与比较的（如 ``WEBHOOK_ENDPOINT``、阈值浮点）不算开关，不入清单。
    """
    root = Path(root) if root else REPO_ROOT
    inventory = {}
    for path in source_files(root):
        text = read_source(path)
        if text is None:
            continue  # 不可读文件：其开关不进清单 → 能力侧落 unknown，端点不炸
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        consts = _module_consts(tree)
        value_reads = {}  # 本模块内未直接比较的 env 读取，待取值域回填
        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare):
                continue
            literals = set()
            for comparator in node.comparators:
                literals |= _literal_set(comparator, consts)
            if not literals:
                continue
            nested = list(_env_reads_in(node, consts))
            if not nested:
                continue
            for name, default in nested:
                entry = inventory.setdefault(name, {
                    'name': name, 'on_literals': set(), 'default': None,
                    'has_default': False, 'files': set(), 'inverted': None,
                })
                entry['on_literals'] |= literals
                entry['files'].add(str(path.relative_to(root)))
                if default is not _MISSING:
                    entry['has_default'] = True
                    entry['default'] = default
        for name, default in _env_reads_in_all(tree, consts):
            entry = inventory.setdefault(name, {
                'name': name, 'on_literals': set(), 'default': None,
                'has_default': False, 'files': set(), 'inverted': None,
            })
            entry['files'].add(str(path.relative_to(root)))
            if default is not _MISSING and not entry['has_default']:
                entry['default'] = default
                entry['has_default'] = True
            if not entry['on_literals']:
                value_reads[name] = default
        # 取值域回填：env 读取的默认值本身是某个「成员比较」取值域的成员
        # （POSERUN_PRIMARY_GATE 默认 'conservative' ∈ PRIMARY_GATE_POLICIES），
        # 则该变量的候选取值即该取值域；无此关联的普通配置项（路径、目录名）不入清单。
        domains = _membership_domains(tree, consts)
        for name, default in list(value_reads.items()):
            match = next((d for d in domains
                          if isinstance(default, str) and default in d), None)
            if match:
                inventory[name]['on_literals'] |= set(match)
                inventory[name]['value_domain'] = True
    for entry in inventory.values():
        entry['inverted'] = bool(re.search(r'(^|_)(DISABLED|OFF)$', entry['name']))
        entry['files'] = sorted(entry['files'])
        entry['boolean'] = _ON_LITERAL in entry['on_literals']
        entry.setdefault('value_domain', False)
    # 只保留有判定取值域的开关；凭证类变量名一律剔除（红线：绝不进入现网视图）。
    return {k: v for k, v in inventory.items()
            if v['on_literals'] and not _CREDENTIAL_NAME_RE.search(k)}


def _env_reads_in(compare, consts):
    yield from _env_reads_in_all(compare, consts)


def _env_reads_in_all(node, consts):
    for sub in ast.walk(node):
        read = _env_name(sub, consts)
        if read:
            yield read


def _membership_domains(tree, consts):
    """模块里被用于 ``in CONST``／``== CONST 成员`` 的取值域常量集合们。"""
    domains = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            for comparator in node.comparators:
                literals = _literal_set(comparator, consts)
                if len(literals) >= 2:
                    domains.append(literals)
    return domains


def parse_capability_claims(root=None):
    """读 release_info.CAPABILITIES 声明块及其紧邻注释。

    返回 ``{cap: {'value': 声明值, 'comment_envs': [注释中提到的变量名（按出现序）],
    'comment_on_values': {变量名: 注释给出的开启取值}}}``。注释是文档，不是第二份清单：
    这里只抽取「注释提到了哪些变量名」，变量是否存在由 scan_switches 决定。
    """
    root = Path(root) if root else REPO_ROOT
    text = read_source(root / 'release_info.py')
    if text is None:
        # 声明块读不到＝无注释可比对，能力全部落 unresolved（视图自证失真），端点仍 200。
        return {}
    lines = text.splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line.startswith('CAPABILITIES'))
    except StopIteration:  # pragma: no cover - 结构变了就该红
        return {}
    claims, pending = {}, []
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if line.strip() == '}':
            break
        stripped = line.strip()
        if stripped.startswith('#'):
            pending.append(stripped.lstrip('# ').rstrip())
            continue
        match = _CAP_KEY_RE.match(line)
        if not match:
            continue
        block = list(pending)
        trailing = re.search(r'#\s*(.*)$', line)
        if trailing:
            block.append(trailing.group(1))
        pending = []
        envs, on_values = [], {}
        for chunk in block:
            for token in _TOKEN_RE.findall(chunk):
                pair = re.search(r'\b%s\s*=\s*([A-Za-z0-9_.-]+)' % token, chunk)
                if pair and token not in on_values:
                    on_values[token] = pair.group(1)
                if token not in envs:
                    envs.append(token)
        claims[match.group(1)] = {'value': _claim_value(line), 'comment_envs': envs,
                                  'comment_on_values': on_values}
    return claims


def _claim_value(line):
    raw = re.sub(r',\s*#.*$', '', line.split(':', 1)[1]).strip()
    raw = re.sub(r'#.*$', '', raw).strip().rstrip(',')
    if raw in ('True', 'False'):
        return raw == 'True'
    return raw.strip("'\"")


# 声明值 → 运行态语义族（按值串形态分类，不按能力名手抄）。
_VALUE_FAMILIES = (
    (re.compile(r'^gated'), 'env-gated'),            # 旗标门控，默认关
    (re.compile(r'^enabled$'), 'env-on-presented'),   # 运行时已呈现为开
    (re.compile(r'^(additive|presentation-only|all_devices|automatic|primary-continuity|camp-|allowlist)'), 'always-shipped'),
    (re.compile(r'^offline-'), 'not-runtime'),        # 离线工具，无运行态
    (re.compile(r'^unscored'), 'label'),              # 口径标签，非能力开关
)


def value_family(value):
    if isinstance(value, bool):
        return 'code-boolean'
    for pattern, family in _VALUE_FAMILIES:
        if pattern.search(value or ''):
            return family
    return 'unknown'


def _resolve(cap, claims_entry, inventory):
    """能力 → 主开关名（含取值语义）。返回 (env 名或 None, 相关 env 列表, 开启取值)。"""
    cap_tokens = _tokens(cap)
    glob = [name for name in inventory if cap_tokens and cap_tokens <= _tokens(name)]
    commented = [name for name in claims_entry.get('comment_envs', []) if name in inventory]
    if len(glob) == 1:
        primary = glob[0]
    elif len(glob) > 1:
        inter = [name for name in glob if name in commented]
        pool = inter or glob
        primary = min(pool, key=lambda n: len(_tokens(n) - _tokens(cap) - _GENERIC_TOKENS))
    elif commented:
        primary = commented[0]
    else:
        return None, commented, None
    on_value = claims_entry.get('comment_on_values', {}).get(primary)
    entry = inventory[primary]
    if on_value and on_value not in entry['on_literals']:
        on_value = None  # 注释取值与源码取值域不符 → 不采信，交回测试红
    return primary, sorted(set(glob) | set(commented)), on_value


def build_flag_view(capabilities, inventory=None, claims=None, environ=None, config=None,
                    root=None, presented=None):
    """组装 ``/api/health`` 的 ``flags`` 运行态视图（只读、纯布尔与变量名）。

    ``config`` 是本进程 app.config：旗标实际生效值以它为准（启动时由 env 落入），
    缺失才回落读 env——避免「代码读 env、端点报 env」而运行态另有其值的第三层失真。
    ``presented`` 是端点即将返回的 capabilities 字典（含运行时动态覆盖）；只在
    与静态声明不一致时记 ``presented``，把「设计口径 vs 表上现值 vs 运行态」三层摆全。
    """
    inventory = inventory if inventory is not None else scan_switches(root)
    claims = claims if claims is not None else parse_capability_claims(root)
    environ = os.environ if environ is None else environ
    config = config or {}
    by_capability, by_env, mismatch = {}, {}, []
    for cap, declared in capabilities.items():
        claim = claims.get(cap, {'value': declared, 'comment_envs': [], 'comment_on_values': {}})
        family = value_family(declared)
        primary, related, on_value = _resolve(cap, claim, inventory)
        item = {'declared': declared}
        if presented and cap in presented and presented[cap] != declared:
            item['presented'] = presented[cap]
        # 运行态由 env 决定的三类：旗标门控声明、已呈现为开、以及「声明为布尔常量但代码里
        # 确有同名开关」的裸布尔项（后者是本次要修的失真：常量说 True 而现网 env 可能关着）。
        if family in ('env-gated', 'env-on-presented') or (primary and family == 'code-boolean'):
            if not primary:
                item.update({'effective': 'on' if family == 'env-on-presented' else 'n/a',
                             'source': 'unresolved', 'env': []})
            else:
                state = _env_state(inventory[primary], environ, config, on_value)
                item.update({'effective': state, 'source': 'env', 'env': [primary]})
                if inventory[primary]['inverted']:
                    item['polarity'] = 'disable-when-on'
                if on_value and not inventory[primary]['boolean']:
                    item['on_value'] = on_value
                if len(related) > 1:
                    item['related_env'] = related
        elif family == 'code-boolean':
            item.update({'effective': 'on' if declared else 'off', 'source': 'code-constant'})
            if related:
                item['related_env'] = related
        elif family == 'always-shipped':
            # 随发行无条件在场（additive／呈现层／口径常量）——不是旗标，别冒充旗标。
            item.update({'effective': 'on', 'source': 'no-switch'})
            if related:
                item['related_env'] = related
        elif family == 'not-runtime':
            item.update({'effective': 'n/a', 'source': 'offline-tool'})
        elif family == 'label':
            item.update({'effective': 'n/a', 'source': 'declaration-label'})
        else:
            item.update({'effective': 'n/a', 'source': 'unclassified'})
        by_capability[cap] = item
        if family == 'env-gated' and item['effective'] == 'on':
            mismatch.append(cap)
    for name, entry in sorted(inventory.items()):
        owners = sorted(cap for cap, item in by_capability.items() if name in item.get('env', []))
        if not entry['boolean']:
            # 取值门（POSERUN_PRIMARY_GATE=conservative|persistent）本身没有 on/off 语义：
            # 开没开要按能力侧的 on_value 判。这里只给源码里的取值域，绝不给 env 现值。
            by_env[name] = {'effective': 'n/a', 'polarity': 'value-switch',
                            'values': sorted(entry['on_literals']), 'owners': owners}
            continue
        by_env[name] = {
            'effective': _env_state(entry, environ, config, None),
            'polarity': 'disable-when-on' if entry['inverted'] else 'enable-when-set',
            'default_on': bool(entry['has_default'] and entry['default'] in entry['on_literals']),
            # 键名刻意不叫 'capabilities'：/api/health 的 capabilities 对象字节自 2.31.0
            # 起被 proof 钉住（切片按字面量定位首个 '"capabilities":'），此处同名会埋雷。
            'owners': owners,
        }
    gated = [cap for cap, item in by_capability.items()
             if value_family(item['declared']) == 'env-gated']
    # 「失真」＝声明写着默认关、运行态实开，且 capabilities 表上并没有把这个能力动态改口成
    # enabled 的项（表上已改口的两项由 presented 字段自证，不计入失真）。
    distorted = sorted(cap for cap in mismatch
                       if by_capability[cap].get('presented') != 'enabled')
    return {
        'model': {'declared': 'release_info.CAPABILITIES＝设计口径',
                  'effective': 'flags＝本实例运行态（布尔＋变量名，无 env 值）'},
        'summary': {
            'capabilities': len(by_capability),
            'declared_gated': len(gated),
            'gated_effective_on': len(mismatch),
            'gated_effective_off': len(gated) - len(mismatch),
            'distorted': len(distorted),
            'switches': len(by_env),
            'switches_on': sum(1 for v in by_env.values() if v['effective'] == 'on'),
            'unresolved_gated': sorted(c for c in gated if by_capability[c]['source'] == 'unresolved'),
            'unclassified_values': sorted(c for c, v in by_capability.items()
                                          if v['source'] == 'unclassified'),
        },
        'mismatch': sorted(mismatch),
        'distorted': distorted,
        'by_capability': by_capability,
        'by_env': by_env,
    }


def _env_state(entry, environ, config, on_value):
    """单开关现值：app.config 优先（启动落地值），回落 env；只输出布尔。"""
    literals = {on_value} if on_value else set(entry['on_literals'])
    lowered = {str(l).strip().lower() for l in literals}
    live = config.get(entry['name'], _MISSING) if isinstance(config, dict) else _MISSING
    if live is _MISSING:
        raw = environ.get(entry['name'], entry['default'] if entry['has_default'] else None)
    else:
        raw = live
    if isinstance(raw, bool):
        truth = raw
    else:
        truth = isinstance(raw, str) and raw.strip().lower() in lowered
    return 'on' if truth else 'off'


# 源码扫描是进程内常量（运行期源码不变），只做一次；/api/health 每次调用走缓存。
_SCAN_CACHE = {}
_CLAIMS_CACHE = {}


def _cached(scan_key, factory, cache):
    if scan_key not in cache:
        cache[scan_key] = factory()
    return cache[scan_key]


def runtime_flags(static_capabilities, presented_capabilities=None, config=None, root=None):
    """/api/health 入口：静态声明＋本进程实际生效值 → 运行态视图（无 env 值泄露）。

    ``static_capabilities`` 必须是 ``release_info.CAPABILITIES``（设计口径），
    ``presented_capabilities`` 是端点即将返回的表（含运行时动态改口），可为 None。
    """
    tree = str(Path(root).resolve()) if root else str(REPO_ROOT)
    inventory = _cached(tree, lambda: scan_switches(tree), _SCAN_CACHE)
    claims = _cached(tree, lambda: parse_capability_claims(tree), _CLAIMS_CACHE)
    return build_flag_view(static_capabilities, inventory=inventory, claims=claims,
                           environ=os.environ, config=config or {},
                           presented=presented_capabilities)
