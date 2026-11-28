import importlib.util, json, threading, unittest
from http.server import BaseHTTPRequestHandler,HTTPServer
from pathlib import Path
spec=importlib.util.spec_from_file_location('router',Path(__file__).resolve().parents[1]/'freellm_router.py');r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
class H(BaseHTTPRequestHandler):
 def do_GET(self):
  assert self.path=='/v1/models?available=true' and self.headers['Authorization']=='Bearer test'
  rows=[('poolside-laguna-xs-2.1',True),('qwen3.6-27b',True),('north-mini-code',True),('gpt-oss-120b',True),('kilo-auto',True),('free-router',True),('llama-3.2-3b',True),('qwen3guard-gen-8b',True),('qwen2.5-coder-3b',False),('qwen3.5-9b',True)]
  body=json.dumps({'data':[{'id':name,'name':name,'available':True,'execution_status':'ready','supported_parameters':['tools'] if tools else [],'context_window':32768} for name,tools in rows]}).encode()
  self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
 def log_message(self,*a):pass
class Tests(unittest.TestCase):
 def test_filter(self):
  server=HTTPServer(('127.0.0.1',0),H);t=threading.Thread(target=server.serve_forever,daemon=True);t.start();old=r.PORT_BASE
  try:
   r.PORT_BASE=server.server_port-1
   result=r.catalog_models(1,'test')
   self.assertEqual(set(result),{'poolside-laguna-xs-2.1','qwen3.6-27b','north-mini-code','gpt-oss-120b','qwen3.5-9b'})
   self.assertTrue(all(x['tool_call'] for x in result.values()))
  finally:r.PORT_BASE=old;server.shutdown();server.server_close();t.join()
if __name__=='__main__':unittest.main()
