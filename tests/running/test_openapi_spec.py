"""C.4 OpenAPI spec generator + endpoint tests (runtime url_map edition).

The generator introspects the REAL Flask application's ``app.url_map.iter_rules()``
— not an AST approximation and not a toy Flask app. This module:

- Imports the real app (with a disclosed lazy stub for ``docx`` only) and
  reconciles the runtime route table against the generated spec using
  independent set comparison.
- Verifies the ``OPENAPI_SPEC_ENABLED`` flag against the REAL app's
  ``test_client`` — including the original auth hook (``before_request``) —
  not a standalone toy app.
- Keeps the sensitive-content rejection tests (email/phone/secret patterns).

The heavy ``docx`` dependency (Word report generation, never used in route
registration) is lazily stubbed so the real app imports. No route-related
module is stubbed.
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
TOOLS = REPO_ROOT / 'tools' / 'openapi_gen.py'
DOCS = REPO_ROOT / 'docs' / 'openapi.json'

# Load the generator module by file path (it is not a package module).
_spec = importlib.util.spec_from_file_location('openapi_gen', str(TOOLS))
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

validate_spec = _mod.validate_spec
flask_rule_to_openapi_path = _mod.flask_rule_to_openapi_path
SENSITIVE_PATTERNS = _mod.SENSITIVE_PATTERNS
collect_rules = _mod.collect_rules
build_spec = _mod.build_spec
reconcile = _mod.reconcile
_import_real_app = _mod._import_real_app


# ─── Real-app import + runtime reconciliation ───────────────────────────────

@pytest.fixture(scope='module')
def real_app():
    """Import the REAL Flask app (flag on) and yield (app, routes, spec)."""
    app = _import_real_app()
    routes = collect_rules(app)
    spec = build_spec(routes)
    return app, routes, spec


class TestRuntimeReconciliation:
    """The spec must exactly match the REAL app's url_map (independent sets)."""

    def test_reconciliation_passes(self, real_app):
        app, routes, spec = real_app
        ok, report = reconcile(app, routes, spec)
        assert ok, f'reconciliation failed: {json.dumps(report, indent=2)}'

    def test_runtime_rule_count_is_real(self, real_app):
        """The runtime table must be non-trivial (not a toy app)."""
        app, routes, spec = real_app
        # The real app has far more rules than any toy app; assert a floor.
        assert len(routes) >= 100, f'expected >=100 runtime rules, got {len(routes)}'

    def test_every_api_rule_in_spec(self, real_app):
        """Every /api/ + /openapi.json rule must appear in the spec."""
        app, routes, spec = real_app
        for flask_path, method_map in routes.items():
            if not (flask_path.startswith('/api/') or flask_path == '/openapi.json'):
                continue
            openapi_path, _ = flask_rule_to_openapi_path(flask_path)
            assert openapi_path in spec['paths'], f'{flask_path} missing from spec'
            for method in method_map:
                assert method in spec['paths'][openapi_path], (
                    f'{flask_path} {method} missing from spec'
                )

    def test_all_paths_in_spec(self, real_app):
        app, routes, spec = real_app
        assert set(spec['paths']) == {flask_rule_to_openapi_path(r.rule)[0]
                                      for r in app.url_map.iter_rules()}

    def test_spec_ops_equal_runtime_api_ops(self, real_app):
        """Independent-set comparison: spec ops == runtime /api/ ops."""
        app, routes, spec = real_app
        runtime_api_ops = set()
        for rule in app.url_map.iter_rules():
            openapi_path, _ = flask_rule_to_openapi_path(rule.rule)
            for method in rule.methods - {'HEAD', 'OPTIONS'}:
                runtime_api_ops.add((openapi_path, method.lower()))
        spec_ops = set()
        for path, ops in spec['paths'].items():
            for method in ops:
                spec_ops.add((path, method))
        assert spec_ops == runtime_api_ops, (
            f'spec-runtime mismatch: missing={runtime_api_ops - spec_ops} '
            f'extra={spec_ops - runtime_api_ops}'
        )

    def test_multi_method_rules_merged(self, real_app):
        """Rules with multiple methods must be merged into one path entry."""
        app, routes, spec = real_app
        multi = {p: m for p, m in routes.items() if len(m) > 1}
        assert multi, 'expected at least one multi-method rule in the real app'
        for flask_path, method_map in multi.items():
            openapi_path, _ = flask_rule_to_openapi_path(flask_path)
            spec_methods = set(spec['paths'][openapi_path].keys())
            assert spec_methods == set(method_map.keys()), (
                f'{flask_path}: spec methods {spec_methods} != runtime {set(method_map)}'
            )


# ─── Parameter format ────────────────────────────────────────────────────────

class TestParameterFormat:
    """Flask converters must map to correct OpenAPI schemas."""

    def test_int_converter(self):
        path, params = flask_rule_to_openapi_path('/api/running/activities/<int:aid>')
        assert path == '/api/running/activities/{aid}'
        assert params[0] == ('aid', 'int')

    def test_path_converter(self):
        path, params = flask_rule_to_openapi_path('/api/keyframes/<path:filename>')
        assert path == '/api/keyframes/{filename}'
        assert params[0] == ('filename', 'path')

    def test_default_converter(self):
        path, params = flask_rule_to_openapi_path('/api/report/<filename>')
        assert path == '/api/report/{filename}'
        assert params[0] == ('filename', 'default')

    def test_multiple_params(self):
        path, params = flask_rule_to_openapi_path(
            '/api/export/report/<int:record_id>/<fmt>'
        )
        assert path == '/api/export/report/{record_id}/{fmt}'
        assert params[0] == ('record_id', 'int')
        assert params[1] == ('fmt', 'default')

    def test_all_params_required_path(self, real_app):
        """All path parameters must be required=true and in=path."""
        app, routes, spec = real_app
        for path, ops in spec['paths'].items():
            for method, op in ops.items():
                for param in op.get('parameters', []):
                    assert param['in'] == 'path'
                    assert param['required'] is True
                    assert 'schema' in param
                    assert 'type' in param['schema']


# ─── Sensitive-content rejection ─────────────────────────────────────────────

class TestSensitiveRejection:
    """validate_spec must reject specs containing sensitive data (incl. PII)."""

    def _make_spec(self, **overrides):
        base = {
            'openapi': '3.1.0',
            'info': {'title': 'Test', 'version': '0.0.1', 'description': 'test'},
            'paths': {'/api/test': {'get': {'responses': {'200': {'description': 'ok'}}}}},
        }
        base.update(overrides)
        return base

    def test_rejects_api_key(self):
        spec = self._make_spec()
        spec['info']['description'] = 'Use api_key=*** for auth'
        with pytest.raises(ValueError, match='sensitive content'):
            validate_spec(spec)

    def test_rejects_bearer_token(self):
        spec = self._make_spec()
        spec['info']['description'] = 'Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9'
        with pytest.raises(ValueError, match='sensitive content'):
            validate_spec(spec)

    def test_rejects_ip_address(self):
        spec = self._make_spec()
        spec['info']['description'] = 'Server at 192.168.1.100'
        with pytest.raises(ValueError, match='sensitive content'):
            validate_spec(spec)

    def test_rejects_enc_prefix(self):
        spec = self._make_spec()
        spec['info']['description'] = 'Data stored as enc:v1:abc123'
        with pytest.raises(ValueError, match='sensitive content'):
            validate_spec(spec)

    def test_rejects_email(self):
        """PII: email addresses must be rejected."""
        spec = self._make_spec()
        spec['info']['description'] = 'Contact owner at someone@example.com'
        with pytest.raises(ValueError, match='sensitive content'):
            validate_spec(spec)

    def test_rejects_cn_phone(self):
        """PII: mainland China mobile numbers must be rejected."""
        spec = self._make_spec()
        spec['info']['description'] = 'Call ' + '13' + '8' * 9 + ' for support'  # 合成号码夹具（不写死 11 位号串）
        with pytest.raises(ValueError, match='sensitive content'):
            validate_spec(spec)

    def test_rejects_example_keys(self):
        spec = self._make_spec()
        spec['paths']['/api/test']['get']['responses']['200']['example'] = {'id': 1}
        with pytest.raises(ValueError, match='Example data'):
            validate_spec(spec)

    def test_rejects_examples_keys(self):
        spec = self._make_spec()
        spec['paths']['/api/test']['get']['responses']['200']['examples'] = {'json': {'value': 1}}
        with pytest.raises(ValueError, match='Example data'):
            validate_spec(spec)

    def test_accepts_clean_spec(self):
        spec = self._make_spec()
        assert validate_spec(spec) is True

    def test_generated_spec_passes_validation(self, real_app):
        """The actual generated spec (from the real app) must pass validation."""
        app, routes, spec = real_app
        assert validate_spec(spec) is True

    def test_validation_not_bypassed_by_optimize(self):
        """Validation must work even under python -O.

        We verify the source does not gate validation behind __debug__ or
        sys.flags.optimize.
        """
        source = TOOLS.read_text(encoding='utf-8')
        func_start = source.index('def validate_spec')
        func_end = source.index('\ndef ', func_start + 10)
        func_body = source[func_start:func_end]
        if '"""' in func_body:
            doc_end = func_body.index('"""', 4) + 3
            func_body_no_doc = func_body[:func_body.index('"""')] + func_body[doc_end:]
        else:
            func_body_no_doc = func_body
        assert 'if __debug__' not in func_body_no_doc, (
            'validate_spec must not be gated behind __debug__'
        )
        assert 'if sys.flags.optimize' not in func_body_no_doc, (
            'validate_spec must not check sys.flags.optimize'
        )


# ─── Endpoint against the REAL app (flag on / off) ──────────────────────────
# These use the REAL app's test_client — including the original auth hook
# (before_request) — NOT a standalone toy Flask app.

class TestEndpointRealApp:
    """OPENAPI_SPEC_ENABLED against the REAL app's test_client."""

    @pytest.fixture(scope='class')
    def app_on(self, tmp_path_factory):
        """Real app with OPENAPI_SPEC_ENABLED=1 (route registered)."""
        data_dir = tmp_path_factory.mktemp('openapi-on')
        os.environ['OPENAPI_SPEC_ENABLED'] = '1'
        os.environ['POSERUN_DATA_DIR'] = str(data_dir)
        os.environ['DATA_DIR'] = str(data_dir)
        os.environ['AUTH_DB_PATH'] = str(data_dir / 'auth.db')
        # Ensure the spec file exists for the endpoint to serve.
        if not DOCS.exists():
            raise AssertionError('docs/openapi.json missing; run tools/openapi_gen.py')
        app = _import_real_app()
        yield app
        os.environ.pop('OPENAPI_SPEC_ENABLED', None)

    @pytest.fixture(scope='class')
    def app_off(self, tmp_path_factory):
        """Real app with OPENAPI_SPEC_ENABLED unset (route NOT registered).

        The real ``app`` is a module-level singleton, so re-importing in the
        same process returns the cached app (with the flag-on route still
        registered). To get a truly fresh app with the flag off, we run a
        subprocess with the flag unset. The subprocess imports the real app,
        hits /openapi.json via test_client, and returns the status code,
        content-type, and body bytes.
        """
        data_dir = tmp_path_factory.mktemp('openapi-off-sub')
        code = (
            "import sys, os, json, types\n"
            "sys.path.insert(0, " + repr(str(REPO_ROOT)) + ")\n"
            "os.environ.pop('OPENAPI_SPEC_ENABLED', None)\n"
            "os.environ['POSERUN_DATA_DIR'] = " + repr(str(data_dir)) + "\n"
            "os.environ['DATA_DIR'] = " + repr(str(data_dir)) + "\n"
            "os.environ['AUTH_DB_PATH'] = " + repr(str(data_dir / 'auth.db')) + "\n"
            "class _Any:\n"
            "    def __init__(self,*a,**k): pass\n"
            "    def __call__(self,*a,**k): return self\n"
            "    def __getattr__(self,i): return _Any()\n"
            "def _s(n,**a):\n"
            "    m=types.ModuleType(n)\n"
            "    [setattr(m,k,v) for k,v in a.items()]\n"
            "    sys.modules[n]=m\n"
            "_s('docx',Document=_Any)\n"
            "_s('docx.shared',Pt=_Any,Inches=_Any,RGBColor=_Any,Cm=_Any)\n"
            "_s('docx.enum.text',WD_ALIGN_PARAGRAPH=_Any)\n"
            "_s('docx.enum.table',WD_TABLE_ALIGNMENT=_Any)\n"
            "_s('docx.oxml.ns',qn=_Any)\n"
            "import app as appmod\n"
            "c = appmod.app.test_client()\n"
            "r1 = c.get('/openapi.json')\n"
            "r2 = c.get('/nonexistent-route-xyz')\n"
            "print(json.dumps({\n"
            "  'openapi_status': r1.status_code,\n"
            "  'openapi_ct': r1.content_type,\n"
            "  'openapi_body': r1.data.decode('utf-8', 'replace'),\n"
            "  'other_404_status': r2.status_code,\n"
            "  'other_404_body': r2.data.decode('utf-8', 'replace'),\n"
            "}))\n"
        )
        env = dict(os.environ)
        env.pop('OPENAPI_SPEC_ENABLED', None)
        result = subprocess.run(
            [sys.executable, '-c', code],
            capture_output=True, text=True, cwd=str(REPO_ROOT), env=env, timeout=120,
        )
        if result.returncode != 0:
            raise AssertionError(f'app_off subprocess failed: {result.stderr}')
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_flag_on_returns_200(self, app_on):
        client = app_on.test_client()
        r = client.get('/openapi.json')
        assert r.status_code == 200

    def test_flag_on_valid_json(self, app_on):
        client = app_on.test_client()
        r = client.get('/openapi.json')
        data = r.get_json()
        assert data is not None
        assert data['openapi'] == '3.1.0'
        assert 'paths' in data
        assert len(data['paths']) > 0

    def test_flag_on_content_type(self, app_on):
        client = app_on.test_client()
        r = client.get('/openapi.json')
        assert 'application/json' in r.content_type

    def test_flag_off_returns_404(self, app_off):
        """With the flag off, /openapi.json is a REAL 404 (route not registered)."""
        assert app_off['openapi_status'] == 404

    def test_flag_off_404_is_flask_default(self, app_off):
        """The 404 must be Flask's standard HTML 404, not a custom JSON error."""
        assert app_off['openapi_status'] == 404
        assert app_off['openapi_ct'].startswith('text/html')

    def test_flag_off_byte_equivalence_with_other_404(self, app_off):
        """The /openapi.json 404 must be byte-identical to any other 404."""
        assert app_off['openapi_status'] == app_off['other_404_status'] == 404
        assert app_off['openapi_body'] == app_off['other_404_body'], (
            '404 bodies must be byte-identical'
        )

    def test_static_bypass_not_possible(self):
        """openapi.json must NOT live in static/ (no static bypass)."""
        static_dir = REPO_ROOT / 'static'
        assert not (static_dir / 'openapi.json').exists(), (
            'openapi.json must NOT be in static/ (static bypass risk)'
        )

    def test_auth_hook_still_enforced_on_api(self, app_on):
        """The original auth hook (before_request) must still reject unauthenticated
        /api/ requests even with the openapi flag on."""
        client = app_on.test_client()
        r = client.get('/api/running/activities')
        assert r.status_code == 401, 'auth hook must still enforce /api/ session'

    def test_openapi_endpoint_not_behind_auth(self, app_on):
        """/openapi.json is NOT under /api/ so the auth hook does not gate it;
        it is served publicly (the spec itself carries no sensitive data)."""
        client = app_on.test_client()
        r = client.get('/openapi.json')
        assert r.status_code == 200
        assert '未登录' not in r.get_data(as_text=True)


# ─── python -O cannot bypass validation ──────────────────────────────────────

class TestOptimizeBypass:
    """Running the generator under python -O must still validate."""

    def test_generator_source_has_no_debug_gates(self):
        source = TOOLS.read_text(encoding='utf-8')
        main_start = source.index('def main()')
        main_body = source[main_start:]
        assert 'validate_spec(spec)' in main_body
        lines = main_body.split('\n')
        for i, line in enumerate(lines):
            if 'validate_spec' in line and 'def validate_spec' not in line:
                context = '\n'.join(lines[max(0, i - 3):i])
                assert '__debug__' not in context
                assert 'sys.flags.optimize' not in context
