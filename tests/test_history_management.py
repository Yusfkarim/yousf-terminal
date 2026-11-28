"""Offline tests for session titles, preview filtering, and deletion."""
import http.cookiejar
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

ROOT=Path(__file__).resolve().parents[1] / 'codex_web_repo'
sys.path.insert(0,str(ROOT))

class HistoryManagementTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name);self.base=root/'codex';self.account=self.base/'accounts'/'one'/'home';self.workspace=root/'work';self.workspace.mkdir()
        self.sid='12345678-1234-4234-9234-123456789abc';self.path=self.account/'sessions'/'2026'/('rollout-'+self.sid+'.jsonl');self.path.parent.mkdir(parents=True)
        (self.base/'accounts'/'index.json').write_text(json.dumps({'one':{}}))
        recs=[{'type':'session_meta','payload':{'id':self.sid,'cwd':str(self.workspace),'timestamp':'2026-11-15T00:00:00Z'}},
              {'type':'response_item','payload':{'type':'message','role':'user','content':[{'text':'<environment_context><cwd>/secret</cwd></environment_context>'}]}},
              {'type':'response_item','payload':{'type':'message','role':'user','content':[{'text':'ئەمە گفتوگۆی منە'}]}},
              {'type':'response_item','payload':{'type':'message','role':'assistant','content':[{'text':'سڵاو'}]}}]
        self.path.write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in recs))
        keys={'CODEX_HOME':str(self.base),'DEFAULT_CWD':str(self.workspace),'LINK_TOKEN':'test','HOME':str(root)};self.old={k:os.environ.get(k) for k in keys};os.environ.update(keys);self.addCleanup(self.restore_env)
        for k in ('codex_accounts','codex_skills','codex_history'):sys.modules.pop(k,None)
        spec=importlib.util.spec_from_file_location('web_history_tests',ROOT/'codex-web.py');self.web=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.web)
        self.srv=self.web.Server(('127.0.0.1',0),self.web.Handler);threading.Thread(target=self.srv.serve_forever,daemon=True).start();self.addCleanup(self.stop_server)
        self.url='http://127.0.0.1:%d/test/api/'%self.srv.server_port
    def stop_server(self):self.srv.shutdown();self.srv.server_close()
    def restore_env(self):
        for k,v in self.old.items():
            if v is None:os.environ.pop(k,None)
            else:os.environ[k]=v
    def call(self,path,data=None):
        request=urllib.request.Request(self.url+path,None if data is None else json.dumps(data).encode(),{'Content-Type':'application/json'})
        try:
            with urllib.request.urlopen(request,timeout=10) as r:return r.status,json.load(r)
        except urllib.error.HTTPError as e:return e.code,json.load(e)
    def test_previews_titles_persist_and_delete_exact_file(self):
        status,ls=self.call('sessions');self.assertEqual(status,200);item=ls['sessions'][0]
        self.assertEqual(item['preview'],'ئەمە گفتوگۆی منە');self.assertNotIn('environment_context',item['preview'])
        payload={'account':'one','id':self.sid,'title':'کاری نوێ'};status,out=self.call('sessions/rename',payload);self.assertEqual(status,200);self.assertEqual(out['title'],'کاری نوێ')
        self.assertEqual(self.call('sessions')[1]['sessions'][0]['title'],'کاری نوێ');self.assertTrue(self.path.exists())
        status,_=self.call('sessions/rename',{'account':'one','id':self.sid,'title':'  '});self.assertEqual(status,400);self.assertTrue(self.path.exists())
        status,_=self.call('sessions/delete',{'account':'one','id':self.sid});self.assertEqual(status,200);self.assertFalse(self.path.exists());self.assertEqual(self.call('sessions')[1]['sessions'],[])
    def test_delete_rejects_bad_paths_and_running_session(self):
        for account,id in [('one','../../etc/passwd'),('../one',self.sid),('missing',self.sid)]:
            status,_=self.call('sessions/delete',{'account':account,'id':id});self.assertIn(status,(400,404));self.assertTrue(self.path.exists())
        self.web.JOBS['job']={'state':'running','thread_id':self.sid,'account':'one'}
        try:status,_=self.call('sessions/delete',{'account':'one','id':self.sid});self.assertEqual(status,409);self.assertTrue(self.path.exists())
        finally:self.web.JOBS.pop('job',None)

if __name__=='__main__':unittest.main()
