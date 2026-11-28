"""Offline checks for FreeLLMAPI slot routing and credential isolation."""
import importlib.util, os, sqlite3, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('freellm_router',ROOT/'freellm_router.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class FreeLlmTests(unittest.TestCase):
 def test_prefixes(self):
  self.assertEqual([m.match('/free%d/api/keys'%i) for i in range(1,6)],[1,2,3,4,5])
  for value in ['/free0/','/free6/','/free1x/','/oc1/']: self.assertIsNone(m.match(value))
 def test_own_database_and_unchanged_default(self):
  olddata,oldstart,oldcatalog=m.DATA,m.start,m.catalog_models
  try:
   with tempfile.TemporaryDirectory() as d:
    m.DATA=d;m.start=lambda n:True;m.catalog_models=lambda n,key:{'qwen3.6-27b': {'name':'Qwen','tool_call':True,'limit':{'context':32000,'output':4096}}}
    for n in (1,2):
     p=Path(d)/('oc%d'%n);p.mkdir()
     with sqlite3.connect(p/'freeapi.db') as c:
      c.execute('create table settings (key text, value text)')
      c.execute('insert into settings values (?,?)',('unified_api_key','dummy-key-%d'%n))
    a,b=m.config(1),m.config(2)
    self.assertNotIn('model',a)
    a=a['provider']['server-freellmapi'];b=b['provider']['server-freellmapi']
    self.assertNotEqual(a['options']['apiKey'],b['options']['apiKey'])
    self.assertNotEqual(a['options']['baseURL'],b['options']['baseURL'])
  finally:m.DATA,m.start,m.catalog_models=olddata,oldstart,oldcatalog
if __name__=='__main__':unittest.main()
