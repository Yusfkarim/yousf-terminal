"""Account pool for the Qoder IDE desktop (slot 13).

The IDE keeps its login in two places under the desktop home:
  .config/Qoder/User/globalStorage/state.vscdb   (secret://aicoding.auth.*)
  .config/Qoder/Local Storage/leveldb/           (web session written at login)
Capturing those files per account and restoring them - with a quick IDE
restart while the X desktop and the visitor's VNC stay up - is the whole
rotation: credits of one account run out, the next account's session is
swapped in and the IDE comes back already logged in.
"""
import hashlib, json, os, re, shutil, sqlite3, subprocess, threading, time, uuid
try:
    import pwd
except ImportError:                            # non-linux test boxes
    pwd = None

QHOME = os.environ.get('QODER_POOL_HOME', '/data/extra-desktops/qoder')
CFG = os.path.join(QHOME, '.config', 'Qoder')
POOL_FILE = os.environ.get('QODER_POOL_FILE',
                           '/data/extra-desktops/qoder-pool.json')
POOL_DIR = os.environ.get('QODER_POOL_DIR', '/data/extra-desktops/qoder-pool')
IDE_EXE = '/data/extra-ides/opt/qoder/usr/share/qoder/qoder'
IDE_USER = 'ide13'
IDE_DISPLAY = ':93'
LOG_DIR = os.path.join(QHOME, '.qoder', 'logs')
_pool_lock = threading.Lock()
_watch_thread = None

# files that carry the login, relative to QHOME
AUTH_PATHS = [
    os.path.join('.config', 'Qoder', 'User', 'globalStorage', 'state.vscdb'),
    os.path.join('.config', 'Qoder', 'User', 'globalStorage', 'state.vscdb-wal'),
    os.path.join('.config', 'Qoder', 'Local Storage'),
]

# Electron/Chromium on Linux without a keyring protects state.vscdb secrets
# with the well-known os_crypt fallback key; the IDE refreshes creditUsage
# itself, so reading it locally gives the exact Credits-panel numbers.
_PEANUTS_KEY = hashlib.pbkdf2_hmac('sha1', b'peanuts', b'saltysalt', 1,
                                  16).hex()
_SPACES_IV = '20' * 16
VSCDB = os.path.join(CFG, 'User', 'globalStorage', 'state.vscdb')


def _secret_json(key, dbpath=None):
    """Decrypt one `secret://` row of a state.vscdb (live or snapshot)."""
    try:
        db = sqlite3.connect('file:' + (dbpath or VSCDB) + '?mode=ro', uri=True)
        try:
            row = db.execute('select value from ItemTable where key=?',
                             (key,)).fetchone()
        finally:
            db.close()
        if not row:
            return None
        val = row[0]
        text = val.decode('utf-8', 'replace') if isinstance(val, bytes) \
            else str(val)
        raw = bytes(json.loads(text)['data'])
        if raw[:3] != b'v10':
            return None
        r = subprocess.run(['openssl', 'enc', '-d', '-aes-128-cbc',
                            '-K', _PEANUTS_KEY, '-iv', _SPACES_IV],
                           input=raw[3:], capture_output=True)
        if r.returncode != 0:
            return None
        return json.loads(r.stdout.decode('utf-8', 'replace'))
    except Exception:                          # noqa: BLE001 - never crash
        return None


def _entry_userid(eid):
    """Which account a stored snapshot belongs to, from its own vscdb."""
    dbp = os.path.join(POOL_DIR, eid, os.path.relpath(VSCDB, QHOME))
    if not os.path.exists(dbp):
        return None
    ui = _secret_json('secret://aicoding.auth.userInfo', dbp)
    return (ui or {}).get('id')


def qoder_credits():
    """Live Credits-panel numbers of whichever account the IDE runs now."""
    cu = _secret_json('secret://aicoding.auth.creditUsage')
    if not cu:
        return None
    q = cu.get('userQuota') or {}
    return {'total': q.get('total'), 'used': q.get('used'),
            'remaining': q.get('remaining'),
            'percentage': cu.get('totalUsagePercentage'),
            'exceeded': bool(cu.get('isQuotaExceeded')),
            'expiresAt': cu.get('expiresAt'), 'unit': q.get('unit')}


def qoder_user():
    ui = _secret_json('secret://aicoding.auth.userInfo')
    if not ui:
        return None
    return {'id': ui.get('id'), 'email': ui.get('email'),
            'name': ui.get('name'), 'tag': ui.get('userTag'),
            'exceeded': bool(ui.get('isQuotaExceeded'))}


QUOTA_RE = re.compile(
    r'(?i)(?:quota|credit)s?\b.{0,80}(?:exhaust|exceed|insuffici|limit|run out'
    r'|used up|depleted)|(?:insufficient|exceeded|depleted).{0,60}(?:quota|credit)'
    r'|\bQUOTA_[A-Z_]+\b|\bCREDIT_[A-Z_]+\b')


def _log(line):
    try:
        os.makedirs(os.path.join(QHOME, 'logs'), exist_ok=True)
        with open(os.path.join(QHOME, 'logs', 'pool.log'), 'a',
                  encoding='utf-8') as f:
            f.write('%s %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), line))
    except OSError:
        pass


def pool_load():
    try:
        with open(POOL_FILE, encoding='utf-8') as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d.setdefault('auto', True)
    d.setdefault('entries', [])
    d.setdefault('activeId', None)
    d.setdefault('lastRotation', None)
    d.setdefault('offsets', {})
    return d


def pool_save(d):
    tmp = POOL_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, POOL_FILE)


def _walk(rel):
    """Existing files under QHOME for one capture path (file or directory)."""
    base = os.path.join(QHOME, rel)
    if os.path.isfile(base):
        return [rel]
    out = []
    for root, _dirs, files in os.walk(base):
        for name in files:
            full = os.path.join(root, name)
            out.append(os.path.relpath(full, QHOME))
    return out


def pool_capture(label=''):
    """Snapshot the live IDE login as a new pool entry (or refresh it)."""
    user = qoder_user() or {}
    uid = user.get('id') or ''
    with _pool_lock:
        d0 = pool_load()
        match = None
        if uid:
            for e in d0['entries']:
                if e.get('userId') == uid or \
                        _entry_userid(e.get('id')) == uid:
                    match = e
                    break
        eid = match['id'] if match else 'q-%s' % uuid.uuid4().hex[:8]
        dest = os.path.join(POOL_DIR, eid)
        if match:                      # same account again: refresh snapshot
            shutil.rmtree(dest, ignore_errors=True)
        os.makedirs(dest, exist_ok=True)
    got = 0
    for rel in AUTH_PATHS:
        for f in _walk(rel):
            src = os.path.join(QHOME, f)
            dst = os.path.join(dest, f)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            got += 1
    if not got:
        shutil.rmtree(dest, ignore_errors=True)
        return False, 'no auth files found - sign in inside Qoder first'
    with _pool_lock:
        d = pool_load()
        ent = match
        if ent is None:
            ent = {'id': eid, 'addedAt': time.time(), 'status': 'ready'}
            d['entries'].append(ent)
            d.setdefault('activeId', None)
            if d['activeId'] is None:
                d['activeId'] = eid
                ent['status'] = 'active'
        if (label or '').strip():
            ent['label'] = label.strip()
        elif not ent.get('label'):
            ent['label'] = user.get('email') or \
                ('ئەکاونت %d' % (len(d['entries'])))
        ent.update({'userId': uid or ent.get('userId'),
                    'email': user.get('email') or ent.get('email'),
                    'plan': user.get('tag') or ent.get('plan'),
                    'files': got, 'capturedAt': time.time()})
        pool_save(d)
    return True, ent


def _chown_ide(path):
    """The IDE runs as ide13; files restored by root must hand over."""
    if pwd is None:
        return
    try:
        uid = pwd.getpwnam(IDE_USER).pw_uid
    except KeyError:
        return
    subprocess.run(['chown', '-R', '%d:%d' % (uid, uid), path],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=False)


def _ide_kill():
    subprocess.run(['pkill', '-TERM', '-u', IDE_USER, '-f', IDE_EXE],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=False)
    for _ in range(20):
        r = subprocess.run(['pgrep', '-u', IDE_USER, '-f', IDE_EXE],
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, check=False)
        if r.returncode != 0:
            return True
        time.sleep(.3)
    subprocess.run(['pkill', '-KILL', '-u', IDE_USER, '-f', IDE_EXE],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=False)
    return True


def _ide_start():
    env = ['runuser', '-u', IDE_USER, '--', 'env',
           'HOME=' + QHOME,
           'XDG_CONFIG_HOME=' + os.path.join(QHOME, '.config'),
           'XDG_CACHE_HOME=' + os.path.join(QHOME, '.cache'),
           'XDG_DATA_HOME=' + os.path.join(QHOME, '.local', 'share'),
           'DISPLAY=' + IDE_DISPLAY,
           'TMPDIR=' + os.path.join(QHOME, '.tmp')]
    log = open(os.path.join(QHOME, 'ide-relaunch.log'), 'ab')
    subprocess.Popen(env + [IDE_EXE, '--no-sandbox', '--disable-dev-shm-usage'],
                     stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                     start_new_session=True)
    return True


def pool_use(eid):
    """Restore one entry's login and bounce only the IDE (desktop stays up)."""
    with _pool_lock:
        d = pool_load()
        ent = next((e for e in d['entries'] if e.get('id') == eid), None)
        if not ent:
            return False, 'unknown entry'
        src = os.path.join(POOL_DIR, eid)
        if not os.path.isdir(src):
            return False, 'snapshot missing on disk'
        _ide_kill()
        # drop the live login, then lay the captured one down
        for rel in AUTH_PATHS:
            live = os.path.join(QHOME, rel)
            if os.path.isdir(live):
                shutil.rmtree(live, ignore_errors=True)
            elif os.path.exists(live):
                for suf in ('', '-wal', '-shm'):
                    try:
                        os.remove(live + suf)
                    except OSError:
                        pass
        restored = 0
        for root, _dirs, files in os.walk(src):
            for name in files:
                s = os.path.join(root, name)
                rel = os.path.relpath(s, src)
                dst = os.path.join(QHOME, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(s, dst)
                restored += 1
        for rel in AUTH_PATHS:
            _chown_ide(os.path.join(QHOME, rel))
        for e in d['entries']:
            e['status'] = 'active' if e is ent else 'ready'
        d['activeId'] = eid
        ent['lastUsedAt'] = time.time()
        pool_save(d)
    _ide_start()
    _log('activated %s (%d files)' % (eid, restored))
    return True, ent.get('label') or eid


def pool_remove(eid):
    with _pool_lock:
        d = pool_load()
        if d.get('activeId') == eid:
            return {'ok': False,
                    'error': 'ئەکاونتی چالاک ناسڕدرێتەوە - سەرەتا دانەیەکی تر چالاک بکە'}
        d['entries'] = [e for e in d['entries'] if e.get('id') != eid]
        pool_save(d)
    shutil.rmtree(os.path.join(POOL_DIR, eid), ignore_errors=True)
    return {'ok': True}


def _quota_hit():
    """Scan the newest IDE run log for a credits/quota error, once only."""
    latest = os.path.join(LOG_DIR, 'latest')
    base = os.path.realpath(latest) if os.path.exists(latest) else LOG_DIR
    if not os.path.isdir(base):
        return None
    d = pool_load()
    offs = d.get('offsets') or {}
    hit = None
    for root, _dirs, files in os.walk(base):
        for name in files:
            if not name.endswith(('.log', '.jsonl', '.txt')):
                continue
            full = os.path.join(root, name)
            try:
                size = os.path.getsize(full)
                off = offs.get(full, 0)
                if size < off:
                    off = 0
                if size == off:
                    continue
                with open(full, 'rb') as f:
                    f.seek(off)
                    chunk = f.read(400 * 1024)
                offs[full] = size
                text = chunk.decode('utf-8', 'replace')
                m = QUOTA_RE.search(text)
                if m:
                    hit = m.group(0)[:120]
            except OSError:
                continue
    with _pool_lock:
        d = pool_load()
        d['offsets'] = offs
        pool_save(d)
    return hit


def pool_rotate(reason='manual'):
    d = pool_load()
    act = d.get('activeId')
    nxt = next((e for e in d['entries']
                if e.get('id') != act and e.get('status') != 'exhausted'),
               None)
    if not nxt:
        return False, 'no other account in the pool'
    if act:
        for e in d['entries']:
            if e.get('id') == act:
                e['status'] = 'exhausted'
        pool_save(d)
    ok, info = pool_use(nxt['id'])
    if ok:
        with _pool_lock:
            d = pool_load()
            d['lastRotation'] = {'at': time.time(), 'from': act,
                                 'to': nxt['id'], 'reason': reason}
            pool_save(d)
        _log('rotated %s -> %s (%s)' % (act, nxt['id'], reason))
    return ok, info


def _pool_watch():
    while True:
        time.sleep(30)
        try:
            d = pool_load()
            cred = qoder_credits()
            if cred and d.get('activeId'):
                with _pool_lock:
                    d = pool_load()
                    for e in d['entries']:
                        if e.get('id') == d.get('activeId'):
                            e['credits'] = cred
                    pool_save(d)
            dead = bool(cred and (cred.get('exceeded')
                                  or (cred.get('remaining') is not None
                                      and cred['remaining'] <= 0)))
            if not d.get('auto') or len(d['entries']) < 2:
                # still advance offsets so old errors never fire later
                _quota_hit()
                continue
            if dead:
                pool_rotate('credits-zero (%s/%s)'
                            % (cred.get('used'), cred.get('total')))
                continue
            hit = _quota_hit()
            if hit:
                pool_rotate('quota: ' + hit[:60])
        except Exception as e:                      # noqa: BLE001
            _log('watch error: %r' % e)


PAGE = """<!doctype html>
<html lang="ckb" dir="rtl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>پوولی ئەکاونتی Qoder</title>
<style>
:root{--bg:#0b1220;--panel:#111a2c;--line:#243247;--tx:#e8eef7;--mut:#93a9c1}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);
 font:15px/1.7 system-ui,'Noto Kufi Arabic',sans-serif;padding:16px}
h1{font-size:17px;margin:2px 0 10px}h2{font-size:14.5px;margin:14px 0 8px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;
 padding:14px;max-width:760px;margin:0 auto}
button{font:inherit;border:0;border-radius:11px;padding:10px 14px;cursor:pointer;
 font-size:13px;font-weight:700;background:#22314a;color:var(--tx)}
button.pri{background:linear-gradient(135deg,#4fd1c5,#0ea5e9);color:#04121a}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:8px 0}
.prow{display:flex;gap:8px;align-items:center;padding:8px 2px;
 border-bottom:1px solid var(--line);flex-wrap:wrap}
.prow .plab{flex:1;font-size:13px;min-width:150px}
.dot{width:9px;height:9px;border-radius:50%;background:#5b6b81;display:inline-block}
.dot.ok{background:#34d399}.dot.bad{background:#f87171}.dot.wait{background:#fbbf24}
.msg{min-height:20px;font-size:13px;margin:6px 0}
.msg.ok{color:#34d399}.msg.bad{color:#f87171}.msg.wait{color:#fbbf24}
.hint{color:var(--mut);font-size:12.5px}
input[type=text]{font:inherit;background:#0d1526;color:var(--tx);
 border:1px solid var(--line);border-radius:10px;padding:9px 12px;width:190px}
label.chk{display:flex;gap:8px;align-items:center;font-size:13px;font-weight:600}
</style>
<div class="card">
<h1>🧰 پوولی ئەکاونتی Qoder</h1>
<p class="hint">کاتێک کرێدیتی ئەکاونتێک تەواو بوو، لۆگینەکەی ئەکاونتی دواتر
جێی دەگرێتەوە و IDE دووبارە هەڵدەستێتەوە (مێژووی چات و فایلەکانت دەمێننەوە؛
تەنها پەنجەرەی VNC چرکەیەک دووبارە پەیوەست دەبێت).</p>
<label class="chk"><input type="checkbox" id="pauto" checked>
 گەڕانی خۆکار: لەگەڵ بینینی هەڵەی quota/credit لە لۆگی IDE، بگەڕێ بۆ دواتر</label>
<div class="row"><input type="text" id="plabel" placeholder="ناوی ئەکاونت (ئاری)">
 <button class="pri" id="bcap">+ ئەکاونتی ئێستا بگرە</button>
 <button id="brot">🔄 ئێستا بگەڕێ بۆ دواتر</button>
 <button id="bref">نوێکردنەوە</button></div>
<div id="plist"></div>
<div class="msg" id="m1"></div>
<div class="row"><span class="dot" id="d1"></span><span id="s2" class="hint"></span>
<span id="s1" class="hint">—</span></div>
<p class="hint">هەر ئەکاونتێک لەناو Qoder لۆگین بکەیت، دووبارە «+ ئەکاونتی ئێستا بگرە»
لێ بدە بۆ ئەوەی بچێتە پوولەکە. سڕینەوەی ئەکاونتی چالاک ڕێگە پێنەدراوە.</p>
</div>
<script>
const $=id=>document.getElementById(id);
function msg(cls,txt){const m=$('m1');m.className='msg '+cls;m.textContent=txt||'';}
async function api(op,extra){
  const r=await fetch('__pool/api',{method:'POST',
    headers:{'content-type':'application/json'},
    body:JSON.stringify(Object.assign({op},extra||{}))});
  return r.json();
}
function esc(t){return (t||'').replace(/[<>&]/g,
  c=>({'<':'&lt;','>':'&gt;','&':'&amp;'}[c]));}
async function refresh(){
  let j;try{j=await api('list');}catch(e){return;}
  if(!j||!j.ok)return;
  $('pauto').checked=!!j.auto;
  const L=j.entries||[];
  $('plist').innerHTML=L.map(e=>{
    const cls=e.status==='active'?'ok':(e.status==='exhausted'?'bad':'wait');
    const when=e.addedAt?new Date(e.addedAt*1000).toLocaleDateString():'';
    return '<div class="prow"><span class="dot '+cls+'"></span>'
      +'<span class="plab">'+esc(e.label)+' — '+e.files+' فایل · '+when
      +(e.status==='active'?' · چالاک ✓':'')
      +(e.status==='exhausted'?' · کرێدیت تەواو بوو':'')+'</span>'
      +'<button data-use="'+e.id+'">چالاککردن</button>'
      +'<button data-del="'+e.id+'">سڕینەوە</button></div>';
  }).join('')||'<p class="hint">هیچ ئەکاونتێک نییە — لەناو Qoder لۆگین بکە پاشان «+ ئەکاونتی ئێستا بگرە».</p>';
  $('plist').querySelectorAll('[data-use]').forEach(b=>b.onclick=async()=>{
    msg('wait','IDE دەکوژێنرێتەوە و بە ئەکاونتەکە هەڵدەستێتەوە… (٥-١٠ چرکە)');
    const r=await api('use',{id:b.dataset.use});
    msg(r.ok?'ok':'bad',r.ok?('چالاک کرا: '+(r.profile||'')):(r.error||'نەکرا'));
    setTimeout(refresh,4000);});
  $('plist').querySelectorAll('[data-del]').forEach(b=>b.onclick=async()=>{
    const r=await api('remove',{id:b.dataset.del});
    msg(r.ok?'ok':'bad',r.ok?'سڕایەوە.':(r.error||'نەسڕایەوە.'));refresh();});
  if(j.credits&&j.credits.total!=null){
    $('s2').textContent='کرێدیت: '+(j.credits.remaining??'—')+' / '
      +j.credits.total+' ماوە ('+(j.user&&j.user.email?j.user.email:'')+')'
      +(j.credits.exceeded?' — تەواو بووە!':'');}
  else $('s2').textContent='';
  const lr=j.lastRotation;
  if(lr){$('d1').className='dot ok';
    $('s1').textContent='دواین گەڕان: '+new Date(lr.at*1000).toLocaleTimeString()
      +' · هۆکار: '+lr.reason;}
  else{$('d1').className='dot '+(L.length?'wait':'');
    $('s1').textContent=L.length+' ئەکاونت لە پوولدا · گەڕانی خۆکار: '
      +(j.auto?'چالاک':'ناچالاک');}
}
$('bcap').onclick=async()=>{
  msg('wait','لۆگینی ئێستای IDE دەگیرێت…');
  const r=await api('capture',{label:$('plabel').value});
  msg(r.ok?'ok':'bad',r.ok?('زیادکرا: '+r.entry.label):r.error);
  $('plabel').value='';refresh();};
$('brot').onclick=async()=>{
  msg('wait','دەگەڕێت بۆ ئەکاونتی دواتر…');
  const r=await api('rotate');
  msg(r.ok?'ok':'bad',r.ok?('چالاک کرا: '+(r.profile||'')):(r.error||'نەکرا'));
  setTimeout(refresh,4000);};
$('bref').onclick=refresh;
$('pauto').onchange=async()=>{await api('auto',{on:$('pauto').checked});refresh();};
refresh();setInterval(refresh,6000);
</script>
</html>
"""


def _json(h, obj, status=200):
    body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
    h.send_response(status)
    h.send_header('Content-Type', 'application/json; charset=utf-8')
    h.send_header('Content-Length', str(len(body)))
    h.send_header('Cache-Control', 'no-store')
    h.end_headers()
    h.wfile.write(body)


def handle(h):
    """Serve /tool-qoder/__pool (page) and /tool-qoder/__pool/api (ops)."""
    global _watch_thread
    if _watch_thread is None or not _watch_thread.is_alive():
        _watch_thread = threading.Thread(target=_pool_watch, daemon=True,
                                         name='qoder-pool-watch')
        _watch_thread.start()
    path = h.path.split('?')[0]
    if h.command == 'GET':
        body = PAGE.encode('utf-8')
        h.send_response(200)
        h.send_header('Content-Type', 'text/html; charset=utf-8')
        h.send_header('Content-Length', str(len(body)))
        h.send_header('Cache-Control', 'no-store')
        h.end_headers()
        h.wfile.write(body)
        return
    if h.command != 'POST' or not path.endswith('/api'):
        return h.send_error(405)
    try:
        n = int(h.headers.get('Content-Length') or 0)
        req = json.loads(h.rfile.read(n).decode('utf-8') or '{}') if n else {}
    except (ValueError, UnicodeDecodeError):
        req = {}
    op = req.get('op')
    if op == 'list':
        d = pool_load()
        return _json(h, {'ok': True, 'entries': d['entries'],
                         'auto': bool(d.get('auto')),
                         'activeId': d.get('activeId'),
                         'credits': qoder_credits(),
                         'user': qoder_user(),
                         'lastRotation': d.get('lastRotation')})
    if op == 'capture':
        ok, ent = pool_capture(str(req.get('label') or ''))
        return _json(h, {'ok': ok, 'entry': ent if ok else None,
                         'error': None if ok else ent})
    if op == 'use':
        ok, info = pool_use(str(req.get('id') or ''))
        return _json(h, {'ok': ok, 'profile': info if ok else None,
                         'error': None if ok else info})
    if op == 'remove':
        return _json(h, pool_remove(str(req.get('id') or '')))
    if op == 'rotate':
        ok, info = pool_rotate('manual')
        return _json(h, {'ok': ok, 'profile': info if ok else None,
                         'error': None if ok else info})
    if op == 'auto':
        with _pool_lock:
            d = pool_load()
            d['auto'] = bool(req.get('on'))
            pool_save(d)
        return _json(h, {'ok': True, 'auto': d['auto']})
    return _json(h, {'ok': False, 'error': 'unknown op'}, 400)
