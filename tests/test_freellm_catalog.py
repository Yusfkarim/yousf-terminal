import importlib.util, json, threading, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
spec=importlib.util.spec_from_file_location('router',Path(__file__).resolve().parents[1]/'freellm_router.py');router=importlib.util.module_from_spec(spec);spec.loader.exec_module(router)
class H(BaseHTTPRequestHandler):
 def do_GET(self):
  assert self.path=='/v1/models?available=true'
  assert self.headers['Authorization']=='Bearer sample-test'
  data={'data':[
   {'id':'auto','name':'Auto','available':True},
   {'id':'claude-opus-4-5','name':'Opus slot','available':True},
   {'id':'qwen3.6-27b','name':'Qwen3.6 27B','available':True,'execution_status':'ready','context_window':64000,'supported_parameters':['tools']},
   {'id':'no-tools','name':'No Tools','available':True,'execution_status':'ready','supported_parameters':[]},
   {'id':'disabled','available':False,'execution_status':'ready'},
   {'id':'needs-key','available':True,'execution_status':'needsKey'}]}
  body=json.dumps(data).encode();self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
 def log_message(self,*a):pass
class CatalogTest(unittest.TestCase):
 def test_catalog_filters_aliases_and_sets_capabilities(self):
  srv=HTTPServer(('127.0.0.1',0),H);thread=threading.Thread(target=srv.serve_forever,daemon=True);thread.start();old=router.PORT_BASE
  try:
   router.PORT_BASE=srv.server_port-1
   models=router.catalog_models(1,'sample-test')
   self.assertEqual(set(models),{'qwen3.6-27b'})
   self.assertEqual(models['qwen3.6-27b']['limit']['context'],64000)
   self.assertTrue(models['qwen3.6-27b']['tool_call'])
   self.assertNotIn('no-tools',models)
  finally: router.PORT_BASE=old;srv.shutdown();srv.server_close();thread.join()
if __name__=='__main__': unittest.main()
