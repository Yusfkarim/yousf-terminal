import os, sys, json, threading, unittest, urllib.request, urllib.error
from unittest.mock import patch
from http.server import ThreadingHTTPServer
sys.path.insert(0,os.path.dirname(os.path.dirname(__file__)))
os.environ['TERM_USER']='test'; os.environ['TERM_PASS']='test-password'
import app
class TestIDEs(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.server=ThreadingHTTPServer(('127.0.0.1',0),app.H)
  threading.Thread(target=cls.server.serve_forever,daemon=True).start()
 @classmethod
 def tearDownClass(cls): cls.server.shutdown();cls.server.server_close()
 def req(self,path,cookie=None,data=None):
  req=urllib.request.Request('http://127.0.0.1:%d%s'%(self.server.server_port,path),data=data,headers={'Cookie':cookie or '', 'Content-Type':'application/json'})
  try:
   with urllib.request.build_opener(NoRedirect()).open(req,timeout=5) as r: return r.status,dict(r.headers),r.read()
  except urllib.error.HTTPError as e:return e.code,dict(e.headers),e.read()
 def test_auth_and_start_and_stop(self):
  for n,module,name in [(10,app.vscode_desktop,'vscode'),(11,app.android_desktop,'android')]:
   with patch.object(module,'start',return_value=True) as start,patch.object(module,'stop') as stop:
    self.assertIn(self.req('/'+name+'-desktop/')[0],(401,302,403)); start.assert_not_called()
    cookie='auth='+app.SESSION
    status,headers,_=self.req('/'+name+'-desktop/',cookie);self.assertEqual(status,302);self.assertIn(name+'-desktop/vnc.html',headers['Location']);start.assert_called_once()
    status,_,_=self.req('/api/stop',cookie,json.dumps({'n':n}).encode());self.assertEqual(status,200);stop.assert_called_once()
 def test_stop_not_authorized(self):
  with patch.object(app.vscode_desktop,'stop') as s:
   code,_,_=self.req('/api/stop',data=b'{"n":10}');self.assertIn(code,(401,302,403));s.assert_not_called()
class NoRedirect(urllib.request.HTTPRedirectHandler):
 def redirect_request(self,*args,**kw):return None
if __name__=='__main__':unittest.main()
