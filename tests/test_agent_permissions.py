"""Ensure agent writes are scoped to skills, and read-only stays read-only."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import urllib.request

ROOT = Path(__file__).resolve().parents[1] / 'codex_web_repo'
sys.path.insert(0, str(ROOT))

class AgentPermissionTests(unittest.TestCase):
    def test_skill_dirs_only_in_workspace_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); home=root/'home'; acct=root/'account'; work=root/'workspace'
            for p in (home,acct,work): p.mkdir()
            output=root/'args.json'; exe=root/'fake-codex'
            exe.write_text('#!/usr/bin/env python3\nimport sys,json\nopen('+repr(str(output))+',"w").write(json.dumps(sys.argv))\nprint(json.dumps({"type":"thread.started","thread_id":"test"}),flush=True)\n')
            exe.chmod(0o755)
            values={'HOME':str(home),'CODEX_HOME':str(root/'main'),'DEFAULT_CWD':str(work),'LINK_TOKEN':'test','CODEX_BIN':str(exe)}
            old={k:os.environ.get(k) for k in values};os.environ.update(values)
            try:
                sys.modules.pop('codex_accounts',None);sys.modules.pop('codex_skills',None)
                spec=importlib.util.spec_from_file_location('web_permissions_test',ROOT/'codex-web.py');web=importlib.util.module_from_spec(spec);spec.loader.exec_module(web)
                web.accounts.pick=lambda **kw:{'slug':'main','home':str(acct)}
                server=web.Server(('127.0.0.1',0),web.Handler)
                threading.Thread(target=server.serve_forever,daemon=True).start()
                try:
                    for sandbox in ('workspace-write','read-only'):
                        body=json.dumps({'prompt':'test','sandbox':sandbox,'model':'model'}).encode()
                        req=urllib.request.Request(f'http://127.0.0.1:{server.server_port}/test/api/run',body,{'Content-Type':'application/json'})
                        with urllib.request.urlopen(req,timeout=15) as response: response.read()
                        args=json.loads(output.read_text())
                        if sandbox=='workspace-write':
                            self.assertEqual(args.count('--add-dir'),2)
                            self.assertIn(str(home/'.agents/skills'),args)
                            self.assertIn(str(acct/'skills'),args)
                            self.assertNotIn(str(acct),args)
                        else: self.assertNotIn('--add-dir',args)
                finally: server.shutdown();server.server_close()
            finally:
                for key,val in old.items():
                    if val is None: os.environ.pop(key,None)
                    else: os.environ[key]=val

if __name__=='__main__': unittest.main()
