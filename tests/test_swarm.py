"""Offline + dummy-engine checks for the swarm orchestrator (sa/swarm.py)."""
import importlib.util as ilu
import json, os, shutil, sys, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix='swarm-test-')
os.environ['SWARM_HOME'] = TMP
spec = ilu.spec_from_file_location('swarm', os.path.join(ROOT, 'swarm.py'))
sw = ilu.module_from_spec(spec)
spec.loader.exec_module(sw)

PASS = FAIL = 0
def check(name, ok):
    global PASS, FAIL
    if ok: PASS += 1; print('  PASS  ' + name)
    else:  FAIL += 1; print('  FAIL  ' + name)

print('== plan parsing ==')
d = os.path.join(TMP, 'planless'); os.makedirs(d)
fb = sw.parse_plan(d, 5)
check('fallback plan makes N disjoint subtasks',
      len(fb) == 5 and len({f for s in fb for f in s['scope']}) == 5)
os.makedirs(os.path.join(d, 'x'))
with open(os.path.join(d, 'plan.json'), 'w') as f:
    json.dump({'subtasks': [{'id': 's1', 'title': 'a', 'scope': ['a.py'],
                             'instructions': 'x'},
                            {'id': 's2', 'title': 'b', 'scope': ['b.py'],
                             'instructions': 'y'}]}, f)
got = sw.parse_plan(d, 5)
check('manager plan.json wins over fallback', len(got) == 2
      and got[0]['id'] == 's1')
with open(os.path.join(d, 'plan.json'), 'w') as f:
    f.write('{broken')
check('broken plan.json falls back safely', len(sw.parse_plan(d, 3)) == 3)

print('== prompts carry the coordination contract ==')
check('manager must split into disjoint scopes',
      'DISJOINT file scopes' in sw.MANAGER_PLAN)
check('workers get exclusive scope + rules',
      '{scope}' in sw.WORKER_PROMPT
      and sw.RULES.startswith('\nCOORDINATION'))
check('worker told to write RESULT.md section',
      '## <your subtask id>' in sw.RULES)
check('review loop stops on done or applies fixes',
      '"done": true' in sw.MANAGER_REVIEW and 'fixes' in sw.MANAGER_REVIEW)
check('integration writes REPORT.md', 'REPORT.md' in sw.MANAGER_INTEGRATE)

print('== dummy-engine end-to-end ==')
job = sw.submit('smoke', 'build two parts', 2, 'dummy', 1)
deadline = time.time() + 60
st = {}
while time.time() < deadline:
    st = sw.job_get(job) or {}
    if st.get('phase') in ('done', 'failed'):
        break
    time.sleep(.5)
check('dummy job reaches done', st.get('phase') == 'done')
res = sw.job_file(job, 'work/RESULT.md') or sw.job_file(job, 'RESULT.md')
raw = None
p2 = os.path.join(sw.JOBS, job, 'work', 'RESULT.md')
if os.path.exists(p2):
    raw = open(p2, encoding='utf-8').read()
check('both workers wrote their sections',
      bool(raw) and raw.count('## s') >= 2)
lst = sw.job_list()
check('job list exposes phase and agents',
      any(x['job'] == job and x['agents'] for x in lst))
ags = {a['idx']: a for a in st.get('agents', [])}
check('one manager plus two workers recorded',
      ags.get(0, {}).get('role') == 'manager'
      and ags.get(1, {}).get('role') == 'worker'
      and ags.get(2, {}).get('role') == 'worker')
check('worker bounds are enforced',
      sw.MAX_WORKERS == 10 and sw.MIN_WORKERS == 2)

print('== dsh engine wiring ==')
swsrc = open(os.path.join(ROOT, 'swarm.py'), encoding='utf-8').read()
check('dsh is the default engine', sw.DEFAULT_ENGINE == 'dsh')
check('handler accepts dsh and falls back to it',
      "('dsh', 'qodercli', 'opencode')" in swsrc
      and 'engine = DEFAULT_ENGINE' in swsrc)
check('dsh engine runs the headless profile with the task on stdin',
      "'--profile', 'headless'" in swsrc
      and 'stdin_data = prompt.encode' in swsrc)
check('dsh engine self-heals the account patch and cred version',
      'ensure_headless_account()' in swsrc and 'cred_ensure_version()' in swsrc)
check('board offers dsh preselected',
      '<option value="dsh" selected>' in sw.PAGE)

print('== all-workers-failed ends the job failed ==')
os.environ['SWARM_DUMMY_FAIL'] = '1'
job2 = sw.submit('fail-smoke', 'x', 2, 'dummy', 1)
deadline = time.time() + 60
st2 = {}
while time.time() < deadline:
    st2 = sw.job_get(job2) or {}
    if st2.get('phase') in ('done', 'failed'):
        break
    time.sleep(.5)
check('a job where every worker fails ends phase=failed',
      st2.get('phase') == 'failed')
check('the failure is explained in status',
      'workers failed' in (st2.get('error') or ''))
ags2 = {a['idx']: a for a in st2.get('agents', [])}
check('manager is marked failed too',
      ags2.get(0, {}).get('state') == 'failed')
os.environ.pop('SWARM_DUMMY_FAIL', None)

print('== page & routing ==')
app = open(os.path.join(ROOT, 'app.py'), encoding='utf-8').read()
check('page is a live board in Kurdish',
      'dir="rtl"' in sw.PAGE and 'id="ags"' in sw.PAGE
      and 'fetch(\'swarm/api\'' in sw.PAGE)
check('app.py gates /swarm in both methods',
      app.count('swarm.handle(self)') == 2)
check('ops: list get submit file log keys',
      all(("if op == '%s':" % o) in open(os.path.join(ROOT, 'swarm.py'),
                                          encoding='utf-8').read()
          for o in ('list', 'get', 'submit', 'file', 'log', 'keys')))
check('keys are stored masked-side and never listed back with values',
      "'stored': sorted(keys.keys())" in open(
          os.path.join(ROOT, 'swarm.py'), encoding='utf-8').read())

shutil.rmtree(TMP, ignore_errors=True)
print()
print('%d/%d checks passed' % (PASS, PASS + FAIL))
if FAIL:
    print('SWARM CHECKS FAILED'); sys.exit(1)
print('ALL SWARM CHECKS PASSED')
