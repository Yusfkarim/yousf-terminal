"""Coordinated multi-agent swarm: one manager + N workers on one task.

A job lives in /data/swarm/jobs/<id>/:
  TASK.md        the assignment, written once
  plan.json      manager's decomposition (subtasks with disjoint file scopes)
  work/          the shared git repo every agent works in
  agents/<n>.log per-agent transcript
  review.json    manager's review between rounds
  REPORT.md      manager's final integration report
  status.json    live board consumed by the /swarm page

Engines: 'dsh' (default) runs `dsh --profile headless` — the DeepSeek Harness
agent CLI on the *signed-in DeepSeek account* (the same grant the web UI uses,
read straight from .credentials.yaml, so the deepseek account pool applies);
'qodercli' (authenticated through the Qoder desktop account, so its credits -
and the qoder account pool - pay for the swarm) runs as ide13; 'opencode' runs
as root with whatever provider keys were pasted into the swarm settings
(stored in /data/swarm/env.json, never echoed back).
"""
import json, os, re, shutil, subprocess, threading, time, uuid

SWARM_HOME = os.environ.get('SWARM_HOME', '/data/swarm')
JOBS = os.path.join(SWARM_HOME, 'jobs')
ENV_FILE = os.path.join(SWARM_HOME, 'env.json')
QODERCLI = '/data/extra-desktops/qoder/.qodersec/bin/qodercli'
QODER_USER = 'ide13'
QODER_HOME = '/data/extra-desktops/qoder'
OPENCODE = 'opencode'
# dsh headless — the DeepSeek Harness agent CLI. It runs on the *account*
# the user already signed in with (the same grant the web UI chats with), so
# the swarm needs no extra API key; the account only needs balance.
DSH_ROOT = '/data/deepseek-harness'
DSH_NODE = '/data/node24/bin/node'
DSH_BIN = '/data/dsh-npm/node_modules/@deepseek-ai/dsh/lib/bin.js'
DEFAULT_ENGINE = 'dsh'
MAX_WORKERS = 10
MIN_WORKERS = 2
_jobs_lock = threading.Lock()
_threads = {}

RULES = """
COORDINATION RULES (break them and the swarm fails):
- The shared repo is work/ . Only create or modify files listed in YOUR scope.
- Never edit TASK.md, plan.json, status.json or another agent's files.
- Read anything you need; write only inside your scope.
- When done, write RESULT.md at the repo root section for your subtask id:
  start it with the line "## <your subtask id>" and summarise what you built.
- Keep changes minimal and consistent with the conventions in TASK.md.
"""

MANAGER_PLAN = """You are the MANAGER of a swarm of {workers} worker agents.
Read TASK.md in the current directory. Decompose the task into exactly
{workers} subtasks that can be built IN PARALLEL with DISJOINT file scopes
(no file may appear in two scopes; shared files like README.md belong to the
manager, not to workers).
Write plan.json in the current directory with exactly this shape:
{{"subtasks": [{{"id": "s1", "title": "...", "scope": ["path/a.py"],
 "instructions": "..."}}]}}
Then stop. Do not implement anything yourself."""

WORKER_PROMPT = """You are WORKER {idx} of {total} in a coordinated swarm.
Your subtask id: {sid} - title: {title}
Instructions from the manager:
{instructions}
Your exclusive file scope (only these paths may be created/modified):
{scope}
{rules}
Implement your subtask now inside work/ ."""

MANAGER_REVIEW = """You are the MANAGER. Workers finished round {round}.
Read every "## sN" section of work/RESULT.md and inspect work/ with git diff.
Decide: is the combined result complete and coherent per TASK.md?
Write review.json in the current directory:
{{"done": true}}  OR  {{"done": false, "fixes": [{{"id": "sN",
"notes": "what to change"}}]}}
Then stop."""

MANAGER_INTEGRATE = """You are the MANAGER. All rounds finished.
Integrate the workers' output inside work/ (you may now touch any file,
resolve overlaps, wire modules together, add a short README section).
Run any quick sanity check available (python3 -m py_compile, node --check...).
Write REPORT.md in the current directory: what was built, per-subtask
summary, how to run it, known gaps. Then stop."""


def _log(job, line):
    try:
        with open(os.path.join(JOBS, job, 'orchestrator.log'), 'a',
                  encoding='utf-8') as f:
            f.write('%s %s\n' % (time.strftime('%H:%M:%S'), line))
    except OSError:
        pass


def _status(job, **patch):
    path = os.path.join(JOBS, job, 'status.json')
    with _jobs_lock:
        try:
            with open(path, encoding='utf-8') as f:
                st = json.load(f)
        except (OSError, ValueError):
            st = {'job': job, 'phase': 'new', 'agents': []}
        st.update(patch)
        st['updatedAt'] = time.time()
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(st, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    return st


def _agent_patch(job, idx, **patch):
    path = os.path.join(JOBS, job, 'status.json')
    with _jobs_lock:
        try:
            with open(path, encoding='utf-8') as f:
                st = json.load(f)
        except (OSError, ValueError):
            st = {'job': job, 'phase': 'new', 'agents': []}
        ag = next((a for a in st['agents'] if a.get('idx') == idx), None)
        if ag is None:
            ag = {'idx': idx}
            st['agents'].append(ag)
        ag.update(patch)
        ag['at'] = time.time()
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(st, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)


def env_keys():
    try:
        with open(ENV_FILE, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _run_engine(engine, cwd, prompt, job, idx, timeout=1800):
    """Run one agent turn; returns (ok, tail-of-log)."""
    logp = os.path.join(JOBS, job, 'agents', '%d.log' % idx)
    os.makedirs(os.path.dirname(logp), exist_ok=True)
    stdin_data = None
    if engine == 'dsh':
        # `dsh --profile headless -` reads the task from stdin and prints the
        # answer to stdout; the account provider is enabled by the headless
        # cordis.patch.yml that deepseek_harness.ensure_headless_account()
        # keeps in place (the shipped headless bundle disables it).
        try:
            import deepseek_harness as _dh
            _dh.ensure_headless_account()
            _dh.cred_ensure_version()
        except Exception:
            pass                            # best-effort; the run shows why
        cmd = [DSH_NODE, DSH_BIN, '--profile', 'headless',
               '--permission-mode', 'danger-full-access', '-']
        env = dict(os.environ)
        env['HOME'] = os.path.join(DSH_ROOT, 'home')
        env['DSH_HOME'] = os.path.join(DSH_ROOT, 'home', '.dsh')
        env['PATH'] = '/data/node24/bin:' + env.get('PATH', '')
        stdin_data = prompt.encode('utf-8')
    elif engine == 'qodercli':
        cmd = ['runuser', '-u', QODER_USER, '--', 'env',
               'HOME=' + QODER_HOME,
               'XDG_CONFIG_HOME=' + os.path.join(QODER_HOME, '.config'),
               'XDG_CACHE_HOME=' + os.path.join(QODER_HOME, '.cache'),
               'XDG_DATA_HOME=' + os.path.join(QODER_HOME, '.local', 'share'),
               'TMPDIR=' + os.path.join(QODER_HOME, '.tmp'),
               QODERCLI, '-p', prompt, '--permission-mode', 'bypass_permissions']
        env = None
    elif engine == 'opencode':
        cmd = [OPENCODE, 'run', '--pure', prompt]
        env = dict(os.environ)
        env.update(env_keys())
    else:                                   # dummy engine for tests/smoke
        if os.environ.get('SWARM_DUMMY_FAIL') == '1':
            cmd = ['/bin/false']
        else:
            cmd = ['/bin/sh', '-c',
                   'printf "## %s\\ndummy did work\\n" "%s" >> work/RESULT.md'
                   % (os.environ.get('SWARM_DUMMY_ID', 's?'), idx)]
        env = None
    with open(logp, 'ab') as lf:
        try:
            r = subprocess.run(
                cmd, cwd=cwd, env=env, stdout=lf, stderr=lf, timeout=timeout,
                input=stdin_data,
                stdin=subprocess.DEVNULL if stdin_data is None else None)
            ok = r.returncode == 0
        except subprocess.TimeoutExpired:
            ok = False
        except OSError as e:
            with lf:
                lf.write(('spawn error: %r\n' % e).encode())
            ok = False
    try:
        with open(logp, 'rb') as lf:
            tail = lf.read()[-400:].decode('utf-8', 'replace')
    except OSError:
        tail = ''
    return ok, tail


def parse_plan(text, workers):
    """Manager's plan.json, with a safe generic fallback."""
    try:
        with open(os.path.join(text, 'plan.json'), encoding='utf-8') as f:
            d = json.load(f)
        subs = d.get('subtasks') or []
        subs = [s for s in subs if isinstance(s, dict) and s.get('id')]
        if subs:
            return subs[:MAX_WORKERS]
    except (OSError, ValueError):
        pass
    return [{'id': 's%d' % i,
             'title': 'بەشی %d لە ئیشەکە' % i,
             'scope': ['part%d/' % i],
             'instructions': 'Implement part %d of TASK.md inside part%d/ '
                             'so it plugs into the others.' % (i, i)}
            for i in range(1, workers + 1)]


def _chown_job(job):
    subprocess.run(['chown', '-R', '%s:%s' % (QODER_USER, QODER_USER),
                    os.path.join(JOBS, job)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=False)


def run_job(job):
    base = os.path.join(JOBS, job)
    try:
        with open(os.path.join(base, 'job.json'), encoding='utf-8') as f:
            cfg = json.load(f)
        engine = cfg.get('engine', DEFAULT_ENGINE)
        workers = max(MIN_WORKERS, min(MAX_WORKERS, int(cfg.get('workers', 5))))
        rounds = max(1, min(3, int(cfg.get('rounds', 2))))
    except (OSError, ValueError):
        _status(job, phase='failed', error='bad job.json')
        return
    _chown_job(job)
    # 1) plan
    _status(job, phase='planning')
    _agent_patch(job, 0, role='manager', state='planning', engine=engine)
    ok, _t = _run_engine(engine, base, MANAGER_PLAN.format(workers=workers),
                         job, 0)
    subs = parse_plan(base, workers)
    _status(job, phase='working', subtasks=len(subs))
    _log(job, 'plan: %d subtasks (manager ok=%s)' % (len(subs), ok))
    # 2..R) work + review rounds
    for rnd in range(1, rounds + 1):
        todo = subs
        if rnd > 1:
            try:
                with open(os.path.join(base, 'review.json'),
                          encoding='utf-8') as f:
                    rv = json.load(f)
                if rv.get('done'):
                    break
                fixes = {f.get('id'): f.get('notes', '')
                         for f in rv.get('fixes') or []}
                todo = [s for s in subs if s['id'] in fixes]
                for s in todo:
                    s = dict(s)
                    s['instructions'] += '\nMANAGER FEEDBACK: ' + \
                        fixes.get(s['id'], '')
            except (OSError, ValueError):
                break
        if not todo:
            break
        _status(job, phase='working', round=rnd)
        threads = []
        for i, s in enumerate(todo, 1):
            def work(s=s, i=i):
                _agent_patch(job, i, role='worker', engine=engine,
                             state='working', subtask=s['id'],
                             title=s.get('title', ''))
                prompt = WORKER_PROMPT.format(
                    idx=i, total=len(todo), sid=s['id'],
                    title=s.get('title', ''), scope=json.dumps(
                        s.get('scope') or [], ensure_ascii=False),
                    instructions=s.get('instructions', ''), rules=RULES)
                os.environ['SWARM_DUMMY_ID'] = s['id']
                okw, tail = _run_engine(engine, base, prompt, job, i)
                _agent_patch(job, i, state='done' if okw else 'failed',
                             tail=tail[-160:])
                _log(job, 'worker %s (%s) round %d ok=%s'
                     % (i, s['id'], rnd, okw))
            t = threading.Thread(target=work)
            t.start()
            threads.append(t)
        for t in threads:
            t.join()
        # When every worker of a round failed (engine auth, zero balance, a
        # dead binary) the job cannot produce a result — end it as failed
        # instead of marching through review/integration to a hollow 'done'.
        try:
            with open(os.path.join(JOBS, job, 'status.json'),
                      encoding='utf-8') as f:
                ags = json.load(f).get('agents', [])
        except (OSError, ValueError):
            ags = []
        wstates = [a.get('state') for a in ags if a.get('role') == 'worker']
        if wstates and all(s == 'failed' for s in wstates):
            _agent_patch(job, 0, state='failed')
            _status(job, phase='failed', finishedAt=time.time(),
                    error='all %d workers failed — see agents/*.log '
                          '(engine auth or account balance)' % len(wstates))
            _log(job, 'job failed: all %d workers failed' % len(wstates))
            return
        if rnd == rounds:
            break
        _status(job, phase='reviewing', round=rnd)
        _agent_patch(job, 0, state='reviewing')
        _run_engine(engine, base, MANAGER_REVIEW.format(round=rnd), job, 0)
    # 3) integrate
    _status(job, phase='integrating')
    _agent_patch(job, 0, state='integrating')
    _run_engine(engine, base, MANAGER_INTEGRATE, job, 0)
    _agent_patch(job, 0, state='done')
    _status(job, phase='done', finishedAt=time.time())
    _log(job, 'job done')


def submit(title, desc, workers, engine, rounds):
    job = 'j-%s' % uuid.uuid4().hex[:8]
    base = os.path.join(JOBS, job)
    os.makedirs(os.path.join(base, 'work'), exist_ok=True)
    os.makedirs(os.path.join(base, 'agents'), exist_ok=True)
    with open(os.path.join(base, 'TASK.md'), 'w', encoding='utf-8') as f:
        f.write('# %s\n\n%s\n' % (title or 'ئیش', desc or ''))
    with open(os.path.join(base, 'job.json'), 'w', encoding='utf-8') as f:
        json.dump({'engine': engine, 'workers': workers, 'rounds': rounds,
                   'title': title, 'createdAt': time.time()}, f,
                  ensure_ascii=False)
    subprocess.run(['git', 'init', '-q', 'work'], cwd=base,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=False)
    _status(job, phase='new', title=title, engine=engine,
            workers=workers, agents=[])
    th = threading.Thread(target=run_job, args=(job,), daemon=True,
                          name='swarm-' + job)
    with _jobs_lock:
        _threads[job] = th
    th.start()
    return job


def job_list():
    out = []
    try:
        names = sorted(os.listdir(JOBS))
    except OSError:
        return out
    for n in names:
        try:
            with open(os.path.join(JOBS, n, 'status.json'),
                      encoding='utf-8') as f:
                st = json.load(f)
            out.append({k: st.get(k) for k in
                        ('job', 'title', 'phase', 'round', 'subtasks',
                         'engine', 'workers', 'updatedAt', 'finishedAt')})
            out[-1]['agents'] = [{k: a.get(k) for k in
                                  ('idx', 'role', 'state', 'subtask',
                                   'title', 'engine')}
                                 for a in st.get('agents', [])]
        except (OSError, ValueError):
            continue
    return out


def job_get(job):
    try:
        with open(os.path.join(JOBS, job, 'status.json'),
                  encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def job_file(job, name):
    p = os.path.join(JOBS, job, name)
    if not os.path.isfile(p) or '..' in name:
        return None
    try:
        with open(p, encoding='utf-8', errors='replace') as f:
            return f.read()[-20000:]
    except OSError:
        return None


PAGE = """<!doctype html>
<html lang="ckb" dir="rtl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>swarm — فرە-ئەیجنت</title>
<style>
:root{--bg:#0b1220;--panel:#111a2c;--line:#243247;--tx:#e8eef7;--mut:#93a9c1}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);
 font:15px/1.7 system-ui,'Noto Kufi Arabic',sans-serif;padding:14px}
h1{font-size:17px;margin:2px 0 8px}h2{font-size:14px;margin:12px 0 6px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;
 padding:14px;max-width:980px;margin:0 auto 12px}
button{font:inherit;border:0;border-radius:11px;padding:9px 13px;cursor:pointer;
 font-size:13px;font-weight:700;background:#22314a;color:var(--tx)}
button.pri{background:linear-gradient(135deg,#4fd1c5,#0ea5e9);color:#04121a}
textarea,input,select{font:inherit;background:#0d1526;color:var(--tx);
 border:1px solid var(--line);border-radius:10px;padding:9px 12px;width:100%}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:8px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));
 gap:8px}
.ag{border:1px solid var(--line);border-radius:12px;padding:8px 10px;
 font-size:12.5px;background:#0d1526}
.ag b{display:block;font-size:13px}
.dot{width:9px;height:9px;border-radius:50%;background:#5b6b81;
 display:inline-block;margin-left:5px}
.dot.ok{background:#34d399}.dot.bad{background:#f87171}
.dot.wait{background:#fbbf24}.dot.run{background:#38bdf8;
 animation:p 1s infinite alternate}@keyframes p{to{opacity:.35}}
.msg{min-height:20px;font-size:13px;margin:6px 0}
.msg.ok{color:#34d399}.msg.bad{color:#f87171}.msg.wait{color:#fbbf24}
.hint{color:var(--mut);font-size:12.5px}
pre{background:#0d1526;border:1px solid var(--line);border-radius:10px;
 padding:10px;overflow:auto;max-height:340px;font-size:12px;direction:ltr;
 text-align:left}
.jl{border:1px solid var(--line);border-radius:12px;padding:8px 10px;
 margin:6px 0;cursor:pointer;font-size:13px}
.jl.on{border-color:#38bdf8}
</style>
<div class="card">
<h1>🐝 swarm — ٥‑١٠ ئەیجنت، یەک مەنەجەر، یەک ئیش</h1>
<p class="hint">مەنەجەر ئیشەکە بەش دەکات (plan.json)، کرێکارەکان بە paralel
هەر بەشێک لەناو work/ دروست دەکەن (scopeـی جیاواز)، مەنەجەر پێداچوونەوە
دەکات و چاکسازی دەباتەوە، لە کۆتاییدا REPORT.md دەنووسێت.
ئینجینی بنەڕەت <b>dsh</b>ـە — هەمان ئەکاونتی DeepSeek کە لە Harness چوویتە
ژوورەوە (پێویستی بە باڵانسە). qodercli کرێدیتی Qoder بەکاردەهێنێت، opencode
پێویستی بە کلیلی APIـە (لە خوارەوە دایبنێ).</p>
<input id="t" placeholder="ناوی ئیشەکە">
<textarea id="d" rows="4" placeholder="وەسفی تەواوی ئیشەکە: چی دروست بکرێت، چ پێوانەیەک، چ فایلانەیەک…"></textarea>
<div class="row">
 <select id="w"><option>5</option><option>6</option><option>7</option>
  <option>8</option><option>9</option><option>10</option></select>
 <select id="e"><option value="dsh" selected>dsh (ئەکاونتی DeepSeek)</option>
  <option value="qodercli">qodercli (کرێدیتی Qoder)</option>
  <option value="opencode">opencode (پێویستی کلیلە)</option></select>
 <select id="r"><option value="1">١ خول</option>
  <option value="2" selected>٢ خول</option><option value="3">٣ خول</option></select>
 <button class="pri" id="go">🚀 دەستپێکردنی swarm</button></div>
<div class="row"><input id="k" placeholder="کلیلی opencode (اختیاری): DEEPSEEK_API_KEY=… یان OPENAI_API_KEY=…" style="flex:1">
 <button id="ks">پاشەکەوتکردنی کلیل</button></div>
<div class="msg" id="m"></div>
</div>
<div class="card" id="board" hidden>
<h2 id="jt">—</h2>
<div class="row"><span class="dot" id="jd"></span><span id="js" class="hint"></span>
 <button id="rep">REPORT.md</button><button id="tk">TASK.md</button>
 <button id="pl">plan.json</button><button id="lg">لۆگی مەنەجەر</button></div>
<div class="grid" id="ags"></div>
<pre id="view" hidden></pre>
</div>
<div class="card"><h2>ئیشەکان</h2><div id="jobs"></div></div>
<script>
const $=id=>document.getElementById(id);
let cur=null;
function msg(c,t){const m=$('m');m.className='msg '+c;m.textContent=t||'';}
async function api(op,extra){
  const r=await fetch('swarm/api',{method:'POST',
   headers:{'content-type':'application/json'},
   body:JSON.stringify(Object.assign({op},extra||{}))});
  return r.json();
}
const ST={planning:['run','مەنەجەر پلان دادەڕێژێت'],working:['run','کرێکارەکان کاردەکەن'],
 reviewing:['run','پێداچوونەوە'],integrating:['run','یەکخستن'],
 done:['ok','تەواو بوو ✓'],failed:['bad','شکستی هێنا'],new:['wait','چاوەڕوان']};
async function jobs(){
  const j=await api('list');
  $('jobs').innerHTML=(j.jobs||[]).map(x=>{
   const s=ST[x.phase]||['wait',x.phase];
   return '<div class="jl'+(x.job===cur?' on':'')+'" data-j="'+x.job+'">'
    +'<span class="dot '+s[0]+'"></span> <b>'+x.job+'</b> '
    +(x.title||'').slice(0,40)+' — '+s[1]+'</div>';}).join('')
   ||'<p class="hint">هیچ ئیشێک نییە.</p>';
  $('jobs').querySelectorAll('[data-j]').forEach(el=>el.onclick=()=>{
   cur=el.dataset.j;$('board').hidden=false;$('view').hidden=true;board();});
}
async function board(){
  if(!cur)return;
  const s=await api('get',{job:cur});
  if(!s||!s.ok)return;
  const st=s.state||{};const ph=ST[st.phase]||['wait',st.phase];
  $('jt').textContent=(st.title||cur)+'  ·  '+cur;
  $('jd').className='dot '+ph[0];
  $('js').textContent=ph[1]+(st.round?(' · خولی '+st.round):'')
   +(st.subtasks?(' · '+st.subtasks+' بەش'):'');
  $('ags').innerHTML=(st.agents||[]).slice().sort((a,b)=>a.idx-b.idx)
   .map(a=>{const c=a.state==='done'?'ok':(a.state==='failed'?'bad':
    (a.state==='working'||a.state==='planning'||a.state==='reviewing'
     ||a.state==='integrating'?'run':'wait'));
    return '<div class="ag"><span class="dot '+c+'"></span><b>'
     +(a.role==='manager'?'👑 مەنەجەر':'⚙️ کرێکار '+a.idx)+'</b>'
     +(a.subtask||'')+' '+(a.title||'').slice(0,34)
     +'<br><span class="hint">'+(a.state||'')+' · '+(a.engine||'')+'</span></div>';})
   .join('');
  if(st.phase==='done'||st.phase==='failed')jobs();
}
async function show(name){
  const r=await api('file',{job:cur,name});
  $('view').hidden=false;$('view').textContent=r.text||'(به‌تاڵ)';
}
$('go').onclick=async()=>{
  msg('wait','swarm دەست پێ دەکات…');
  const r=await api('submit',{title:$('t').value,desc:$('d').value,
   workers:+$('w').value,engine:$('e').value,rounds:+$('r').value});
  if(r.ok){cur=r.job;$('board').hidden=false;msg('ok','ئیشەکە دەستی پێکرد: '+r.job);jobs();board();}
  else msg('bad',r.error||'نەکرا');};
$('ks').onclick=async()=>{
  const r=await api('keys',{raw:$('k').value});
  msg(r.ok?'ok':'bad',r.ok?'کلیل پاشەکەوت کرا (mask کراوە).':(r.error||''));
  $('k').value='';};
$('rep').onclick=()=>show('REPORT.md');
$('tk').onclick=()=>show('TASK.md');
$('pl').onclick=()=>show('plan.json');
$('lg').onclick=async()=>{const r=await api('log',{job:cur,idx:0});
  $('view').hidden=false;$('view').textContent=r.text||'(به‌تاڵ)';};
jobs();setInterval(()=>{jobs();if(cur&&!$('board').hidden)board();},4000);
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
        return _json(h, {'ok': True, 'jobs': job_list()})
    if op == 'get':
        st = job_get(str(req.get('job') or ''))
        return _json(h, {'ok': st is not None, 'state': st})
    if op == 'submit':
        try:
            workers = int(req.get('workers') or 5)
            rounds = int(req.get('rounds') or 2)
        except (TypeError, ValueError):
            workers, rounds = 5, 2
        engine = req.get('engine') or DEFAULT_ENGINE
        if engine not in ('dsh', 'qodercli', 'opencode'):
            engine = DEFAULT_ENGINE
        job = submit(str(req.get('title') or '')[:120],
                     str(req.get('desc') or '')[:20000],
                     workers, engine, rounds)
        return _json(h, {'ok': True, 'job': job})
    if op == 'file':
        name = str(req.get('name') or '')
        if name not in ('REPORT.md', 'TASK.md', 'plan.json', 'review.json'):
            return _json(h, {'ok': False, 'error': 'bad name'}, 400)
        return _json(h, {'ok': True,
                         'text': job_file(str(req.get('job') or ''), name)})
    if op == 'log':
        idx = int(req.get('idx') or 0)
        p = os.path.join(JOBS, str(req.get('job') or ''), 'agents',
                         '%d.log' % idx)
        try:
            with open(p, encoding='utf-8', errors='replace') as f:
                txt = f.read()[-20000:]
        except OSError:
            txt = ''
        return _json(h, {'ok': True, 'text': txt})
    if op == 'keys':
        raw = str(req.get('raw') or '').strip()
        keys = env_keys()
        added = []
        for part in re.split(r'[\n;]+', raw):
            if '=' not in part:
                continue
            k, v = part.split('=', 1)
            k = k.strip().upper()
            if re.fullmatch(r'[A-Z][A-Z0-9_]{2,40}', k) and v.strip():
                keys[k] = v.strip()
                added.append(k)
        if added:
            os.makedirs(SWARM_HOME, exist_ok=True)
            with open(ENV_FILE, 'w', encoding='utf-8') as f:
                json.dump(keys, f)
            os.chmod(ENV_FILE, 0o600)
        return _json(h, {'ok': True, 'added': added,
                         'stored': sorted(keys.keys())})
    return _json(h, {'ok': False, 'error': 'unknown op'}, 400)
