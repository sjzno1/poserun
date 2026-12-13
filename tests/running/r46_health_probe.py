"""r46 端点探针（子进程隔离，tests/running/test_flag_truth.py 专用）。

在独立进程里 import 真实 app（生产入口），起 127.0.0.1 高位端口服务，抓三次
/api/health：share_card 关 → 开 → 复原关。目的三件：

1. 证明本片没动 ``capabilities`` 对象本身——三次的对象字节 sha 相同，且等于
   2.31.0 发版钉值（与 proof_flags_off_zero_behavior.py 同一 pin，两处独立取证的交叉核对）；
2. 证明 ``flags`` 随运行态改口而设计口径不改：开态 declared 仍 'gated-default-off'、
   effective 变 'on'、distorted 恰好列出该项；
3. 证明零泄露：探针进程里放置的伪 env 值（endpoint/secret/路径）不得出现在响应里。

绝不改动产品代码；绝不碰 8080/现役容器；数据目录为一次性临时目录。
"""
import hashlib
import json
import os
import pathlib
import sys
import tempfile
import time

tree, port = sys.argv[1], int(sys.argv[2])
data = tempfile.mkdtemp(prefix='r46probe-')
os.environ['AUTH_DB_PATH'] = os.path.join(data, 'auth.db')
os.environ['ADMIN_USERNAME'] = 'admin'
os.environ['ADMIN_PASSWORD'] = 'SyntheticR46Probe-9x'
os.environ['POSERUN_DATA_DIR'] = os.path.join(data, 'data')
os.environ['POSERUN_BACKUP_DIR'] = os.path.join(data, 'reports')
os.environ.pop('FIT_CRC_TOLERANT_IMPORT_ENABLED', None)
os.environ.pop('COACH_RULES_ENABLED', None)
os.environ.pop('SHARE_CARD_ENABLED', None)
# 泄密金丝雀：若视图把非开关 env 的值带出来，下面的断言必红。
CANARIES = {
    'WEBHOOK_ENDPOINT': 'http://canary-r46.invalid/leak-me',
    'WEBHOOK_SECRET': 'canary-r46-secret-4f9c1a',
    'GARMIN_KEY_SECRET': 'canary-r46-key-88be',
    'VIDEO_LIBRARY_ROOT': os.path.join(data, 'canary-videos'),
}
os.environ.update(CANARIES)
os.chdir(data)
sys.path.insert(0, tree)

import app as app_mod  # noqa: E402
import release_info  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

srv = make_server('127.0.0.1', port, app_mod.app, threaded=True)
import threading  # noqa: E402

threading.Thread(target=srv.serve_forever, daemon=True).start()

import http.client  # noqa: E402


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


def caps_sha(body_text):
    """与 r41 同一手法：按字面量定位后 raw_decode，散列原始线字节而非重组 JSON。"""
    tail = body_text.split('"capabilities":', 1)[1]
    _, end = json.JSONDecoder().raw_decode(tail.lstrip())
    return hashlib.sha256(tail[:len(tail) - len(tail.lstrip()) + end].encode('utf-8')).hexdigest()


def raw_get(path):
    """单次 GET，返回 (status, body)——不像 health() 那样等到 200，用于断言状态码本身。"""
    conn = http.client.HTTPConnection('127.0.0.1', srv.server_port, timeout=5)
    conn.request('GET', path)
    resp = conn.getresponse()
    body = resp.read()
    status = resp.status
    conn.close()
    return status, body


PIN = '605f8137295a8b349611708b73785d568f65563b121b8334eff7b5eceffaca90'

off_body = health().decode('utf-8')
off = json.loads(off_body)
off_sha = caps_sha(off_body)
app_mod.app.config['SHARE_CARD_ENABLED'] = True
on_body = health().decode('utf-8')
on = json.loads(on_body)
app_mod.app.config['SHARE_CARD_ENABLED'] = False
back_body = health().decode('utf-8')
back = json.loads(back_body)

# r48 反脆弱门：把扫描根换成一个只装垃圾的目录（AppleDouble 非 UTF-8 ＋ 普通名非 UTF-8），
# 只读健康面必须仍 200、43 项能力齐、旗标全落 unknown，capabilities 对象字节仍等于发版钉值。
# 这正是 r47 票 A 在镜像里撞开的洞（基底遗留 284 个 `._*` → /api/health 500）。
junk = tempfile.mkdtemp(prefix='r48junk-')
with open(os.path.join(junk, '._x.py'), 'wb') as junk_file:
    junk_file.write(b'\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X\x00\x00\x00\x00\x00\xa3\xa4\xa5')
with open(os.path.join(junk, 'broken.py'), 'wb') as junk_file:
    junk_file.write(b'import os\nR48 = os.environ.get("R48_JUNK_ENABLED") == "1"  # \xff\xfe\xa3\n')
flag_truth_mod = sys.modules['running.flag_truth']
real_root = flag_truth_mod.REPO_ROOT
flag_truth_mod.REPO_ROOT = pathlib.Path(junk)
junk_status, junk_raw = raw_get('/api/health')
junk_text = junk_raw.decode('utf-8', 'replace')
junk_body = json.loads(junk_text) if junk_status == 200 else {}
junk_flags = junk_body.get('flags') or {}
junk_summary = junk_flags.get('summary') or {}
junk_caps_sha = caps_sha(junk_text) if junk_status == 200 else ''
flag_truth_mod.REPO_ROOT = real_root
import shutil  # noqa: E402
shutil.rmtree(junk, ignore_errors=True)
srv.shutdown()

flags_off, flags_on = off['flags'], on['flags']
leaks = [v for v in CANARIES.values() if v in json.dumps(off, ensure_ascii=False)]

out = {
    'ok': True,
    'caps_sha_off': off_sha,
    'caps_sha_stable': off_sha == caps_sha(on_body) == caps_sha(back_body) == PIN,
    'caps_key_count': len(off['capabilities']),
    'flags_present': isinstance(flags_off, dict) and bool(flags_off.get('by_capability')),
    'flag_cap_count': len(flags_off['by_capability']),
    'version_stable': off['version'] == on['version'] == release_info.VERSION,
    'off_share_card': off['capabilities']['share_card'],
    'off_effective': flags_off['by_capability']['share_card']['effective'],
    'on_share_card': on['capabilities']['share_card'],
    'on_effective': flags_on['by_capability']['share_card']['effective'],
    'on_declared_unchanged': flags_on['by_capability']['share_card']['declared']
                              == 'gated-default-off',
    'on_distorted': flags_on['distorted'],
    'back_effective': back['flags']['by_capability']['share_card']['effective'],
    'switch_count': len(flags_off['by_env']),
    'leak_free': not leaks,
    'leaked': leaks,
    # r48：垃圾扫描根下的健康面形状（状态码本身即断言对象）
    'junk_status': junk_status,
    'junk_caps_sha_stable': junk_caps_sha == PIN,
    'junk_cap_count': len(junk_flags.get('by_capability') or {}),
    'junk_declared_gated': junk_summary.get('declared_gated'),
    'junk_unresolved_gated': len(junk_summary.get('unresolved_gated') or []),
    'junk_switch_count': len(junk_flags.get('by_env') or {}),
    'junk_leak_free': 'R48_JUNK_ENABLED' not in json.dumps(junk_flags, ensure_ascii=False),
}
out['ok'] = bool(
    out['caps_sha_stable'] and out['flags_present'] and out['caps_key_count'] == 43
    and out['flag_cap_count'] == 43 and out['version_stable']
    and out['off_effective'] == 'off' and out['on_effective'] == 'on'
    and out['on_declared_unchanged'] and out['on_share_card'] == 'gated-default-off'
    and out['on_distorted'] == ['share_card'] and out['back_effective'] == 'off'
    and out['leak_free']
    # 垃圾树里读不出任何开关：43 项能力齐、22 个门控项全落 unknown、端点仍 200。
    and out['junk_status'] == 200 and out['junk_caps_sha_stable']
    and out['junk_cap_count'] == 43 and out['junk_declared_gated'] == 22
    and out['junk_unresolved_gated'] == 22 and out['junk_switch_count'] == 0
    and out['junk_leak_free'])
print(json.dumps(out, ensure_ascii=False))
