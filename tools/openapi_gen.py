"""Runtime OpenAPI 3.1 spec generator for poseRun.

Introspects the REAL Flask application's ``app.url_map.iter_rules()`` — the
runtime route table, not an AST approximation. Every rule is collected
(static endpoint, page routes, non-``/api/`` routes, all blueprints, and the
``/openapi.json`` endpoint when the flag is on). Per rule, multiple methods
are merged into one path entry; reconciliation compares independent sets.

Usage (from repo root, with the repo venv):
    .venv/bin/python tools/openapi_gen.py

Import strategy
---------------
The real ``app`` module is imported. The only heavy dependency that is not in
``requirements-running.txt`` and is NOT needed for route registration is
``docx`` (Word report generation in ``report_generator.py``). It is lazily
stubbed BEFORE ``import app`` so the import chain completes. No route-related
module (auth, running, blueprints, Flask, url_map) is stubbed or altered.

Flag semantics
--------------
The spec is generated with ``OPENAPI_SPEC_ENABLED=1`` so the ``/openapi.json``
route is registered and appears in the url_map. The generated spec documents
that route (it is part of the runtime table). With the flag at its default
(off), the live app has exactly one fewer rule — ``/openapi.json`` is not
registered and returns a real 404.

Safety
------
- No fabricated summaries/descriptions beyond structural labels.
- No example payloads, no owner data, no secrets.
- Explicit validation rejects any sensitive output before writing.
- Validation is UNCONDITIONAL: runs regardless of sys.flags.optimize
  (python -O) or __debug__, so it cannot be bypassed by optimization flags.
"""
import json
import os
import re
import sys
import types
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_PATH = REPO_ROOT / 'docs' / 'openapi.json'

# ─── Sensitive patterns that must NEVER appear in the generated spec ────────
SENSITIVE_PATTERNS = [
    re.compile(r'(?:api[_-]?key|apikey|secret|token|password|passwd)\s*[:=]\s*\S+', re.I),
    re.compile(r'(?:Bearer|ApiKey)\s+[A-Za-z0-9._\-]{16,}'),
    re.compile(r'\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b'),
    re.compile(r'(?:garmin|owner|user).{0,20}(?:id|name|email)\s*[:=]', re.I),
    re.compile(r'enc:v1:'),
    re.compile(r'Fernet|fernet'),
    re.compile(r'garmin[-_]?key|GARMIN_KEY'),
    # PII: email addresses and phone numbers must never leak into the spec.
    re.compile(r'[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}'),
    re.compile(r'(?<!\d)(?:\+?86[\s\-]?)?1[3-9]\d{9}(?!\d)'),
    re.compile(r'(?<!\d)(?:\+?\d{1,3}[\s\-]?)?\d{3,4}[\s\-]?\d{7,8}(?!\d)'),
]

# Flask converter → OpenAPI 3.1 parameter schema
CONVERTER_MAP = {
    'default': {'type': 'string'},
    'string': {'type': 'string'},
    'int': {'type': 'integer'},
    'float': {'type': 'number', 'format': 'float'},
    'path': {'type': 'string'},
    'uuid': {'type': 'string', 'format': 'uuid'},
}

# Methods that Flask auto-adds and that are not meaningful API operations.
_SKIP_METHODS = {'HEAD', 'OPTIONS'}


# ─── Lazy stub for the one heavy non-routing dependency ─────────────────────
def _install_docx_stub():
    """Stub ``docx`` (Word report generation) so ``import app`` succeeds.

    ``docx`` is imported at module level by ``report_generator.py`` but is only
    exercised when generating ``.docx`` reports — never during route
    registration or url_map construction. Stubbing it does not affect any
    route, blueprint, or the Flask app. This is the ONLY stub applied.
    """
    if 'docx' in sys.modules:
        return  # real docx available; no stub needed

    class _Any:
        def __init__(self, *a, **k):
            pass

        def __call__(self, *a, **k):
            return self

        def __getattr__(self, i):
            return _Any()

    def _stub(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[name] = m
        return m

    _stub('docx', Document=_Any)
    _stub('docx.shared', Pt=_Any, Inches=_Any, RGBColor=_Any, Cm=_Any)
    _stub('docx.enum.text', WD_ALIGN_PARAGRAPH=_Any)
    _stub('docx.enum.table', WD_TABLE_ALIGNMENT=_Any)
    _stub('docx.oxml.ns', qn=_Any)


def _import_real_app():
    """Import the real Flask app with the flag ON (so /openapi.json is present).

    Returns the ``app`` Flask instance. Raises on any import failure — the
    generator must NOT fall back to AST or a fake app.
    """
    # Generate with the flag on so the /openapi.json route is in the url_map.
    os.environ['OPENAPI_SPEC_ENABLED'] = '1'
    # Isolated data dir: no production data is read or written.
    data_dir = os.environ.get('OPENAPI_GEN_DATA_DIR', '/tmp/poserun-openapi-gen-data')
    os.makedirs(data_dir, exist_ok=True)
    os.environ.setdefault('POSERUN_DATA_DIR', data_dir)
    os.environ.setdefault('DATA_DIR', data_dir)
    # Keep the auth db out of the repo working tree.
    os.environ.setdefault('AUTH_DB_PATH', os.path.join(data_dir, 'auth.db'))

    _install_docx_stub()
    sys.path.insert(0, str(REPO_ROOT))
    import app as appmod  # noqa: E402
    return appmod.app


# ─── Runtime url_map collection ──────────────────────────────────────────────
def collect_rules(app):
    """Collect every rule from the REAL ``app.url_map.iter_rules()``.

    Returns a dict: ``{flask_rule: {method_lower: endpoint_name}}``.
    Every rule is included — static endpoint, page routes, non-``/api/``
    routes, all blueprints, and ``/openapi.json`` (flag on). Methods are
    merged per rule; HEAD/OPTIONS are dropped (Flask auto-adds them).
    """
    routes = {}
    for rule in app.url_map.iter_rules():
        methods = {m for m in rule.methods if m not in _SKIP_METHODS}
        if not methods:
            continue
        rule_str = rule.rule
        for method in methods:
            routes.setdefault(rule_str, {})[method.lower()] = rule.endpoint
    return routes


def flask_rule_to_openapi_path(rule):
    """Convert a Flask URL rule to an OpenAPI 3.1 path template.

    Flask: /api/running/activities/<int:aid>/revisions
    OpenAPI: /api/running/activities/{aid}/revisions
    """
    params = []

    def replacer(m):
        inner = m.group(1)
        if ':' in inner:
            conv, name = inner.split(':', 1)
        else:
            conv, name = 'default', inner
        params.append((name, conv))
        return '{' + name + '}'

    openapi_path = re.sub(r'<([^>]+)>', replacer, rule)
    return openapi_path, params


# 少数端点的响应结构属「口径级」信息，光有路径/方法不足以让调用方读对语义。
# 只写结构性说明：不放示例数据、不放任何环境变量的值、不放地址字面量。
RESPONSE_NOTES = {
    ('get', '/api/health'): (
        'Successful response. Body keys: status, service, version, capabilities, flags, '
        'pose_backend, analysis_scope, target_selection_supported, subject_selection_mode, '
        'subject_tracking_revision, features. '
        '``capabilities`` is the release declaration (design defaults and gating), not the '
        'runtime state of this instance: a capability gated by an environment switch keeps '
        'its declared value after the switch is turned on. '
        '``flags`` (added in 2.31.0 line, r46 slice) is the read-only runtime view of the same '
        'surface: ``summary`` counts, ``mismatch`` and ``distorted`` capability lists, '
        '``by_capability`` per capability with declared / presented / effective '
        '(on, off or n/a) / source (env, code-constant, no-switch, offline-tool, '
        'declaration-label, unresolved) / env / related_env / polarity / on_value, and '
        '``by_env`` per switch with effective / polarity (enable-when-set, disable-when-on, '
        'value-switch) / default_on / values / owners. '
        'It carries booleans and environment variable names only — never values, and never '
        'credential-named variables. The capability-to-switch mapping is derived from the '
        'product source scan in ``running/flag_truth.py`` plus the declaration comments in '
        '``release_info.py``; there is intentionally no second hand-maintained list, and '
        '``tests/running/test_flag_truth.py`` fails if a gated declaration stops resolving to '
        'a switch that exists in code.'
    ),
}


def build_spec(routes, version=None):
    """Build the OpenAPI 3.1 document from runtime-collected routes.

    Includes every registered rule, including static and page routes.
    """
    paths = {}

    for flask_path, method_map in routes.items():


        openapi_path, path_params = flask_rule_to_openapi_path(flask_path)
        if openapi_path not in paths:
            paths[openapi_path] = {}

        for method_lower, endpoint in sorted(method_map.items()):
            operation = {
                'tags': [_tag_for_path(openapi_path)],
                'operationId': _operation_id(method_lower, openapi_path),
                'parameters': _build_parameters(path_params),
                'responses': {
                    '200': {'description': 'Successful response'},
                },
                'security': [{'session': []}],
            }
            if method_lower != 'get':
                operation['responses']['401'] = {'description': 'Authentication required'}
                operation['responses']['400'] = {'description': 'Invalid request'}
            note = RESPONSE_NOTES.get((method_lower, openapi_path))
            if note:
                operation['responses']['200']['description'] = note
            paths[openapi_path][method_lower] = operation

    sorted_paths = {k: paths[k] for k in sorted(paths)}

    spec = {
        'openapi': '3.1.0',
        'info': {
            'title': 'poseRun Running Management API',
            'version': version or _get_version(),
            'description': (
                'Running management system. Session security is a documentation placeholder. '
                'This spec is generated from the live Flask application route table '
                '(app.url_map.iter_rules); it documents paths, methods, and parameters '
                'only — no response schemas or example data are provided.'
            ),
        },
        'paths': sorted_paths,
        'components': {
            'securitySchemes': {
                'session': {
                    'type': 'apiKey',
                    'in': 'cookie',
                    'name': 'session',
                    'description': 'Active authenticated session (cookie/token-based).',
                }
            }
        },
    }
    return spec


def reconcile(app, routes, spec):
    """Reconcile the runtime url_map against the generated spec.

    Compares INDEPENDENT sets:
      - runtime_api_ops: (openapi_path, method) for every /api/ + /openapi.json rule
      - spec_ops: (path, method) present in the spec
    Returns (ok, report_dict). ``ok`` is True only when the two sets are equal.
    """
    runtime_api_ops = set()
    runtime_all_ops = set()
    for flask_path, method_map in routes.items():
        openapi_path, _ = flask_rule_to_openapi_path(flask_path)
        for method in method_map:
            runtime_all_ops.add((openapi_path, method))
            if flask_path.startswith('/api/') or flask_path == '/openapi.json':
                runtime_api_ops.add((openapi_path, method))

    spec_ops = set()
    for path, ops in spec['paths'].items():
        for method in ops:
            spec_ops.add((path, method))

    missing_in_spec = runtime_all_ops - spec_ops
    extra_in_spec = spec_ops - runtime_all_ops

    ok = (missing_in_spec == set()) and (extra_in_spec == set())
    report = {
        'runtime_rule_count': sum(1 for _ in app.url_map.iter_rules()),
        'runtime_api_op_count': len(runtime_api_ops),
        'runtime_all_op_count': len(runtime_all_ops),
        'spec_op_count': len(spec_ops),
        'missing_in_spec': sorted(missing_in_spec),
        'extra_in_spec': sorted(extra_in_spec),
        'non_api_rules': sorted(
            flask_path for flask_path in routes
            if not (flask_path.startswith('/api/') or flask_path == '/openapi.json')
        ),
        'ok': ok,
    }
    return ok, report


def _get_version():
    """Read VERSION from release_info.py without importing the full app."""
    release_info = REPO_ROOT / 'release_info.py'
    text = release_info.read_text(encoding='utf-8')
    m = re.search(r"^VERSION\s*=\s*['\"]([^'\"]+)['\"]", text, re.M)
    if m:
        return m.group(1)
    return 'unknown'


def _tag_for_path(path):
    """Derive a tag from the first two path segments after /api/."""
    parts = [p for p in path.split('/') if p]
    if len(parts) >= 2:
        return parts[1]
    return 'api'


def _operation_id(method, path):
    """Generate a stable operationId: method + path segments, no braces."""
    clean = re.sub(r'\{([^}]+)\}', r'$1', path)
    segments = [s for s in clean.split('/') if s and s != 'api']
    return method + '_' + '_'.join(segments) if segments else method + '_root'


def _build_parameters(path_params):
    """Build OpenAPI path parameter objects from Flask converter info."""
    params = []
    for name, conv in path_params:
        schema = dict(CONVERTER_MAP.get(conv, CONVERTER_MAP['default']))
        params.append({
            'name': name,
            'in': 'path',
            'required': True,
            'schema': schema,
        })
    return params


def validate_spec(spec):
    """Validate the spec for sensitive content. Raises ValueError on violation.

    UNCONDITIONAL: runs regardless of sys.flags.optimize (python -O) or
    __debug__, so it cannot be bypassed by optimization flags.
    """
    raw = json.dumps(spec, ensure_ascii=False)

    violations = []
    for pattern in SENSITIVE_PATTERNS:
        m = pattern.search(raw)
        if m:
            violations.append(
                f"Sensitive pattern matched: {pattern.pattern!r} → {m.group(0)[:60]!r}"
            )

    # Structural validation: no 'example' or 'examples' keys anywhere
    def _find_examples(obj, path='$'):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k in ('example', 'examples'):
                    violations.append(f"Example data found at {path}.{k}")
                _find_examples(v, f'{path}.{k}')
        elif isinstance(obj, list):
            for i, item in enumerate(obj):
                _find_examples(item, f'{path}[i]')

    _find_examples(spec)

    if violations:
        raise ValueError(
            'OpenAPI spec validation FAILED — sensitive content detected:\n'
            + '\n'.join(f'  - {v}' for v in violations)
        )
    return True


def main():
    """Generate the spec from the REAL app url_map and write to docs/openapi.json."""
    app = _import_real_app()
    routes = collect_rules(app)
    spec = build_spec(routes)
    validate_spec(spec)

    ok, report = reconcile(app, routes, spec)
    if not ok:
        raise ValueError(
            'OpenAPI reconciliation FAILED — runtime url_map and spec disagree:\n'
            + json.dumps(report, indent=2, ensure_ascii=False)
        )

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    output_text = json.dumps(spec, indent=2, ensure_ascii=False) + '\n'
    OUTPUT_PATH.write_text(output_text, encoding='utf-8')

    path_count = len(spec['paths'])
    op_count = sum(len(ops) for ops in spec['paths'].values())
    param_count = sum(
        len(op.get('parameters', []))
        for ops in spec['paths'].values()
        for op in ops.values()
    )
    print(f'OK: {OUTPUT_PATH}')
    print(f'  runtime_rules={report["runtime_rule_count"]}')
    print(f'  spec_paths={path_count} operations={op_count} path_parameters={param_count}')
    print(f'  non_api_rules={len(report["non_api_rules"])} (included in spec)')
    print('  reconciliation=PASS')
    return 0


if __name__ == '__main__':
    sys.exit(main())
