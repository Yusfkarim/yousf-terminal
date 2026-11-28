"""Seven separately owned on-demand desktops behind the main login gate."""
import http.client, os, secrets, socket, subprocess, threading, time
from urllib.parse import urlparse

SLOTS = {
 12: ('deepai', 'DeepAI Code'), 13: ('qoder', 'Qoder IDE'),
 15: ('orca', 'Orca'),
 16: ('qwencoder', 'Qwen Coder (website)'), 17: ('goose', 'Goose'),
}
procs = {}; locks = {n: threading.Lock() for n in SLOTS}
def home(n): return '/data/extra-desktops/' + SLOTS[n][0]
def port(n): return 6080+n
def running(n):
 with locks[n]:
  p=procs.get(n); return bool(p and p.poll() is None)
def start(n):
 with locks[n]:
  p=procs.get(n)
  if p and p.poll() is None: return True
  path=home(n); os.makedirs(path,exist_ok=True)
  pw=os.path.join(path,'.vnc_password')
  if not os.path.exists(pw):
   fd=os.open(pw,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
   with os.fdopen(fd,'w') as f:f.write(secrets.token_hex(4)+'\n')
  with open(os.path.join(path,'desktop.log'),'ab') as f:
   p=subprocess.Popen(['bash','/app/extra-desktop-start.sh',str(n)],stdin=subprocess.DEVNULL,stdout=f,stderr=f,start_new_session=True)
  procs[n]=p; until=time.monotonic()+35
  while time.monotonic()<until and p.poll() is None:
   try:
    with socket.create_connection(('127.0.0.1',port(n)),timeout=.3): return True
   except OSError: time.sleep(.2)
  return False
def stop(n):
 with locks[n]:
  p=procs.get(n)
  if p and p.poll() is None:
   try: os.killpg(p.pid,15)
   except ProcessLookupError: pass
   try: p.wait(timeout=5)
   except subprocess.TimeoutExpired:
    try: os.killpg(p.pid,9)
    except ProcessLookupError: pass
    p.wait()
  procs.pop(n,None)
  subprocess.run(['pkill','-TERM','-u','ide'+str(n)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=False)
def proxy(handler,n):
 prefix='/tool-'+SLOTS[n][0]
 if handler.headers.get('Upgrade','').lower()=='websocket':
  origin=urlparse(handler.headers.get('Origin',''))
  if origin.scheme not in ('http','https') or origin.netloc.lower()!=handler.headers.get('Host','').lower():
   handler.send_error(403);return
 if not running(n): handler.send_error(503,'Desktop is stopped');return
 subpath=urlparse(handler.path).path[len(prefix):] or '/'
 if handler.headers.get('Upgrade','').lower()=='websocket':
  import oc_servers
  return oc_servers._ws_tunnel(handler,port(n),subpath)
 target=subpath+(('?'+handler.path.partition('?')[2]) if '?' in handler.path else '')
 try:
  c=http.client.HTTPConnection('127.0.0.1',port(n),timeout=20)
  c.request('GET',target,headers={'Host':'127.0.0.1','Accept-Encoding':'identity'})
  r=c.getresponse();data=r.read();handler.send_response(r.status)
  for key,value in r.getheaders():
   if key.lower() in ('content-type','last-modified'):handler.send_header(key,value)
  handler.send_header('Content-Length',str(len(data)));handler.send_header('Cache-Control','no-store');handler.send_header('X-Content-Type-Options','nosniff');handler.end_headers()
  if handler.command!='HEAD':handler.wfile.write(data)
  c.close()
 except (OSError,http.client.HTTPException):handler.send_error(502,'Desktop unavailable')
