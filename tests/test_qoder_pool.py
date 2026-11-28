"""Offline checks for the Qoder account pool (sa/qoder_pool.py)."""
import importlib.util as ilu
import json, os, shutil, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix='qpool-test-')
os.environ['QODER_POOL_HOME'] = os.path.join(TMP, 'home')
os.environ['QODER_POOL_FILE'] = os.path.join(TMP, 'pool.json')
os.environ['QODER_POOL_DIR'] = os.path.join(TMP, 'pool')
spec = ilu.spec_from_file_location('qoder_pool',
                                   os.path.join(ROOT, 'qoder_pool.py'))
qp = ilu.module_from_spec(spec)
spec.loader.exec_module(qp)

PASS = 0
FAIL = 0
def check(name, ok):
    global PASS, FAIL
    if ok:
        PASS += 1
        print('  PASS  ' + name)
    else:
        FAIL += 1
        print('  FAIL  ' + name)

Q = qp.QHOME
os.makedirs(os.path.join(Q, '.config', 'Qoder', 'User', 'globalStorage'))
os.makedirs(os.path.join(Q, '.config', 'Qoder', 'Local Storage', 'leveldb'))
with open(os.path.join(Q, '.config', 'Qoder', 'User', 'globalStorage',
                       'state.vscdb'), 'wb') as f:
    f.write(b'sqlite-fake' * 40)
with open(os.path.join(Q, '.config', 'Qoder', 'Local Storage', 'leveldb',
                       '000003.log'), 'wb') as f:
    f.write(b'session=faketoken')

print('== capture / list / remove ==')
ok, e1 = qp.pool_capture('یەکەم')
check('capture stores the live login', ok and e1['files'] == 2)
check('first capture becomes the active entry',
      qp.pool_load()['activeId'] == e1['id'] and e1['status'] == 'active')
ok2, e2 = qp.pool_capture('دووەم')
check('second capture joins as ready', ok2 and e2['status'] == 'ready')
check('pool list sees both entries', len(qp.pool_load()['entries']) == 2)
r = qp.pool_remove(e1['id'])
check('removing the active entry is refused', r['ok'] is False)
r = qp.pool_remove(e2['id'])
check('removing a ready entry works', r['ok'] is True)
check('snapshot dir is gone after remove',
      not os.path.isdir(os.path.join(qp.POOL_DIR, e2['id'])))

print('== quota detector ==')
check('detects insufficient credits',
      bool(qp.QUOTA_RE.search('rpc error: insufficient credits for request')))
check('detects QUOTA_EXCEEDED code', bool(qp.QUOTA_RE.search('QUOTA_EXCEEDED')))
check('detects exhausted plan credits',
      bool(qp.QUOTA_RE.search('Your plan credits are exhausted, upgrade')))
check('ignores unrelated log lines',
      not qp.QUOTA_RE.search('loaded 42 models from endpoint cache'))

logs = os.path.join(Q, '.qoder', 'logs', 'latest')
os.makedirs(logs)
with open(os.path.join(logs, 'a.log'), 'w', encoding='utf-8') as f:
    f.write('line one\n[error] QUOTA_EXCEEDED for chat completion\nline three\n')
hit = qp._quota_hit()
check('log scan finds the quota error once', bool(hit) and 'QUOTA_EXCEEDED' in hit)
check('offsets stop the same error from re-firing', qp._quota_hit() is None)
with open(os.path.join(logs, 'a.log'), 'a', encoding='utf-8') as f:
    f.write('[error] credits exhausted for this account\n')
check('new quota errors fire again', bool(qp._quota_hit()))

print('== rotation guard ==')
ok, info = qp.pool_rotate('test')
check('rotation refuses with a single entry', ok is False and 'pool' in str(info))

print('== page & routing ==')
src = open(os.path.join(ROOT, 'qoder_pool.py'), encoding='utf-8').read()
app = open(os.path.join(ROOT, 'app.py'), encoding='utf-8').read()
check('page is Kurdish RTL with the pool title',
      'dir="rtl"' in qp.PAGE and 'پوولی ئەکاونتی Qoder' in qp.PAGE)
check('page talks to __pool/api', "fetch('__pool/api'" in qp.PAGE)
check('page can capture, rotate, activate and remove',
      all(x in qp.PAGE for x in ('id="bcap"', 'id="brot"',
                                 'data-use=', 'data-del=')))
check('auto toggle reaches the ops', "api('auto',{on:$('pauto').checked})" in qp.PAGE)
check('app.py routes /tool-qoder/__pool behind the login gate',
      app.count('qoder_pool.handle(self)') == 2
      and app.index('authorized(self.headers)') < app.index('qoder_pool.handle'))
check('ops served: list capture use remove rotate auto',
      all(("if op == '%s':" % o) in src
          for o in ('list', 'capture', 'use', 'remove', 'rotate', 'auto')))
check('restore hands ownership back to the IDE user',
      'def _chown_ide(path):' in src and '_chown_ide(os.path.join(QHOME, rel))' in src)
check('watcher rotates only when auto and >=2 entries',
      "if not d.get('auto') or len(d['entries']) < 2:" in src)

print('== direct credits reading ==')
check('secrets are decrypted with the os_crypt fallback key',
      "hashlib.pbkdf2_hmac('sha1', b'peanuts', b'saltysalt', 1" in src
      and "'openssl', 'enc', '-d', '-aes-128-cbc'" in src)
check('state.vscdb is opened read-only so the IDE never locks',
      "?mode=ro" in src)
check('credits come from the IDE-cached creditUsage secret',
      "secret://aicoding.auth.creditUsage" in src
      and 'def qoder_credits():' in src)
check('identity comes from userInfo for labels and dedupe',
      'def qoder_user():' in src and 'def _entry_userid(eid):' in src
      and '_entry_userid(e.get(' in src)
check('rotation fires on zero remaining or isQuotaExceeded',
      "cred.get('remaining') is not None" in src and "cred.get('exceeded')" in src)
check('pool list exposes live credits and user',
      "'credits': qoder_credits()," in src and "'user': qoder_user()," in src)
check('page shows the credits line', 'id="s2"' in qp.PAGE and 'کرێدیت: ' in qp.PAGE)

import subprocess as _sp
if _sp.run(['openssl', 'version'], capture_output=True).returncode == 0:
    payload = {'userQuota': {'total': 300, 'used': 3, 'remaining': 297,
                             'unit': 'credits'},
               'totalUsagePercentage': 0.01, 'isQuotaExceeded': False}
    enc = _sp.run(['openssl', 'enc', '-aes-128-cbc', '-K', qp._PEANUTS_KEY,
                   '-iv', qp._SPACES_IV],
                  input=json.dumps(payload).encode(), capture_output=True)
    blob = b'v10' + enc.stdout
    dbp = os.path.join(qp.CFG, 'User', 'globalStorage', 'state.vscdb')
    if os.path.exists(dbp):
        os.remove(dbp)          # the capture fixture wrote a fake file
    import sqlite3 as _sq
    db = _sq.connect(dbp)
    db.execute('create table if not exists ItemTable(key text, value text)')
    db.execute('insert into ItemTable values (?,?)',
               ('secret://aicoding.auth.creditUsage',
                json.dumps({'type': 'Buffer', 'data': list(blob)})))
    db.commit(); db.close()
    got = qp.qoder_credits()
    check('decrypt round-trip reads the cached quota',
          got and got['remaining'] == 297 and got['total'] == 300)
    check('zero-remaining is flagged dead only when it is zero',
          not (got['remaining'] <= 0) and got['exceeded'] is False)
    ui = {'id': 'test-user-1', 'email': 'a@b.c', 'userTag': 'Pro Trial'}
    enc2 = _sp.run(['openssl', 'enc', '-aes-128-cbc', '-K', qp._PEANUTS_KEY,
                    '-iv', qp._SPACES_IV],
                   input=json.dumps(ui).encode(), capture_output=True)
    db = _sq.connect(dbp)
    db.execute('insert into ItemTable values (?,?)',
               ('secret://aicoding.auth.userInfo',
                json.dumps({'type': 'Buffer', 'data': list(b'v10' + enc2.stdout)})))
    db.commit(); db.close()
    before = len(qp.pool_load()['entries'])
    okc, entc = qp.pool_capture()
    okd, entd = qp.pool_capture()
    check('re-capturing the same account refreshes, never doubles',
          okc and okd and entc['id'] == entd['id']
          and len(qp.pool_load()['entries']) == before + 1
          and entd.get('userId') == 'test-user-1')
    check('snapshot identity is read from the stored vscdb',
          qp._entry_userid(entc['id']) == 'test-user-1')
else:
    print('  SKIP  openssl missing in this box')

shutil.rmtree(TMP, ignore_errors=True)
print()
print('%d/%d checks passed' % (PASS, PASS + FAIL))
if FAIL:
    print('QODER POOL CHECKS FAILED')
    sys.exit(1)
print('ALL QODER POOL CHECKS PASSED')
