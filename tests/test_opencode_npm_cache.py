"""Slot caches stay on ephemeral storage, but accounts and workspaces don't move."""
import importlib.util, os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
class CacheTests(unittest.TestCase):
    def test_per_slot_cache_and_home(self):
        spec=importlib.util.spec_from_file_location('oc_servers_test', ROOT/'oc_servers.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
        class Proc:
            pid=9999
            def poll(self):return None
        with tempfile.TemporaryDirectory() as data, tempfile.TemporaryDirectory() as cache:
            m.BASE_DATA=data; started=[]
            def fake_spawn(*args,**kw):started.append(kw);return Proc()
            def is_open(port):return bool(started)
            with patch.dict(os.environ,{'OPENCODE_NPM_CACHE_ROOT':cache}), patch.object(m.subprocess,'Popen',side_effect=fake_spawn), patch.object(m,'_port_open',side_effect=is_open):
                ok,_=m.start(3)
            self.assertTrue(ok);env=started[0]['env'];self.assertEqual(env['npm_config_cache'],os.path.join(cache,'oc3'));self.assertEqual(env['HOME'],os.path.join(data,'oc3'));self.assertEqual(env['XDG_CONFIG_HOME'],os.path.join(data,'oc3','.config'))
if __name__=='__main__':unittest.main()
