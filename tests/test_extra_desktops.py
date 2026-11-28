import os,sys,json,threading,unittest,urllib.request,urllib.error
from unittest.mock import patch
from http.server import ThreadingHTTPServer
sys.path.insert(0,os.path.dirname(os.path.dirname(__file__)))
os.environ['TERM_USER']='test'; os.environ['TERM_PASS']='test-password'
import app,extra_desktops
class NoRedirect(urllib.request.HTTPRedirectHandler):
 def redirect_request(self,*args,**kw):return None
class ExtraTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.server=ThreadingHTTPServer(('127.0.0.1',0),app.H);threading.Thread(target=cls.server.serve_forever,daemon=True).start()
 @classmethod
 def tearDownClass(cls):cls.server.shutdown();cls.server.server_close()
 def req(self,path,authenticated=False,data=None):
  req=urllib.request.Request('http://127.0.0.1:%d%s'%(self.server.server_port,path),data=data,headers={'Cookie':('auth='+app.SESSION if authenticated else ''),'Content-Type':'application/json'})
  try:
   with urllib.request.build_opener(NoRedirect()).open(req,timeout=5) as r:return r.status,dict(r.headers)
  except urllib.error.HTTPError as e:return e.code,dict(e.headers)
 def test_all_remaining_routes(self):
  for n,(slug,title) in extra_desktops.SLOTS.items():
   with self.subTest(n=n),patch.object(extra_desktops,'start',return_value=True) as st,patch.object(extra_desktops,'stop') as stop:
    self.assertIn(self.req('/tool-'+slug+'/')[0],(401,302,403));st.assert_not_called()
    code,h=self.req('/tool-'+slug+'/',True);self.assertEqual(code,302);self.assertIn('/tool-'+slug+'/vnc.html',h['Location']);st.assert_called_once_with(n)
    code,h=self.req('/api/stop',True,json.dumps({'n':n}).encode());self.assertEqual(code,200);stop.assert_called_once_with(n)
 def test_server_18_removed(self):
  self.assertNotIn(18,extra_desktops.SLOTS)
  self.assertNotEqual(self.req('/tool-cline/',True)[0],200)
 def test_cross_origin_websocket_rejected(self):
  from unittest.mock import Mock
  h=Mock();h.headers={'Upgrade':'websocket','Origin':'https://bad.example','Host':'yusf.fly.dev'}
  extra_desktops.proxy(h,12);h.send_error.assert_called_once_with(403)
if __name__=='__main__':unittest.main()
