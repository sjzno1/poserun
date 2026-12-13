"""r41 健康探针（子进程隔离，tests/running/test_release_2300_capability.py 专用）。

在独立进程里 import app（真实生产入口），起 127.0.0.1 高位端口服务，按
关态→开态→复原关态 三次抓 /api/health，并校验 release_info.SOURCE_COMMIT
与静态 CAPABILITIES 字典在动态呈现后未被回写污染。结果以单行 JSON 打到 stdout。
绝不改动产品代码；绝不碰 8080/现役容器。
"""
import hashlib
import json
import os
import sys
import tempfile

tree, port = sys.argv[1], int(sys.argv[2])
data = tempfile.mkdtemp(prefix='r41probe-')
os.environ['AUTH_DB_PATH'] = os.path.join(data, 'auth.db')
os.environ['ADMIN_USERNAME'] = 'admin'
os.environ['ADMIN_PASSWORD'] = 'SyntheticR41Probe-9x'
os.environ['POSERUN_DATA_DIR'] = os.path.join(data, 'data')
os.environ['POSERUN_BACKUP_DIR'] = os.path.join(data, 'reports')
os.environ.pop('FIT_CRC_TOLERANT_IMPORT_ENABLED', None)
os.environ.pop('COACH_RULES_ENABLED', None)
os.chdir(data)
sys.path.insert(0, tree)

import app as app_mod  # noqa: E402
import release_info  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

srv = make_server('127.0.0.1', port, app_mod.app, threaded=True)
import threading  # noqa: E402
th = threading.Thread(target=srv.serve_forever, daemon=True)
th.start()

import http.client  # noqa: E402
import time  # noqa: E402


def health():
    for _ in range(120):
        try:
            c = http.client.HTTPConnection('127.0.0.1', srv.server_port, timeout=5)
            c.request('GET', '/api/health')
            r = c.getresponse()
            body = r.read()
            c.close()
            if r.status == 200:
                return body
        except OSError:
            pass
        time.sleep(0.5)
    raise RuntimeError('health not ready')


off_body = health().decode('utf-8')
# Decode only to locate the end; hash the original wire representation, not a re-dump.
caps = off_body.split('"capabilities":', 1)[1]
_, end = json.JSONDecoder().raw_decode(caps.lstrip())
caps_bytes = caps[:len(caps) - len(caps.lstrip()) + end].encode('utf-8')
off = json.loads(off_body)
os.environ['COACH_RULES_ENABLED'] = '1'
coach_on = json.loads(health())
del os.environ['COACH_RULES_ENABLED']
app_mod.app.config['FIT_CRC_TOLERANT_IMPORT_ENABLED'] = True
on = json.loads(health())
app_mod.app.config['FIT_CRC_TOLERANT_IMPORT_ENABLED'] = False
back = json.loads(health())
srv.shutdown()

out = {
    'off_caps_sha256': hashlib.sha256(caps_bytes).hexdigest(),
    'coach_off': off['capabilities']['coach_focus'],
    'coach_on': coach_on['capabilities']['coach_focus'],
    'version_off': off['version'],
    'version_on': on['version'],
    'caps_off': off['capabilities'].get('fit_crc_tolerant'),
    'caps_on': on['capabilities'].get('fit_crc_tolerant'),
    'caps_back': back['capabilities'].get('fit_crc_tolerant'),
    'n_caps_off': len(off['capabilities']),
    'n_caps_on': len(on['capabilities']),
    'static_after': release_info.CAPABILITIES.get('fit_crc_tolerant'),
    'source_commit': release_info.SOURCE_COMMIT,
    'other_caps_equal': {k: v for k, v in off['capabilities'].items()
                         if k != 'fit_crc_tolerant'} ==
                        {k: v for k, v in on['capabilities'].items()
                         if k != 'fit_crc_tolerant'},
}
print(json.dumps(out))
