import json,os,re,subprocess,time,sys,threading,tempfile,http.server,urllib.request
from pathlib import Path
root=Path(__file__).resolve().parent
home=Path(tempfile.mkdtemp(dir=root))
engine=Path(sys.argv[1]).resolve()/'Contents/Resources/engine'
tpl=sys.argv[2]
class Fake(http.server.BaseHTTPRequestHandler):
 def do_POST(self):
    d=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
    assert d["model"]=="fixture"
    task=d['messages'][1]['content']
    if '写 edit.json' in task:
        data=dict(keep=[dict(i=int(k),text=t) for k,t in re.findall(r'^#(\d+) \[.*?\] (.+)$',task,re.M)])
    else:
        data=dict(style="bold",title=dict(text="学习剪辑",s=0,e=2,color="white",cy=300),keywords=[],zooms=[],chapters=[],behind=[],cutouts=[],audio={},sfx=[],scenes=([dict(type="glass",s=0.3,e=1.7,words=["学习剪辑"])] if tpl=="B" else []))
    print("fixture",data,flush=True)
    self.send_response(200);self.end_headers()
    self.wfile.write(json.dumps(dict(choices=[dict(message=dict(content=json.dumps(data)))])).encode())
server=http.server.HTTPServer(('127.0.0.1',0),Fake)
threading.Thread(target=server.serve_forever,daemon=True).start()
env=dict(HOME=str(home),PATH='/usr/bin:/bin',TMPDIR=str(home),LOCAL_TEST_COMPLETIONS_PORT=str(server.server_port),LANG='en_US.UTF-8')
start=time.monotonic()
print(home,flush=True)
p=subprocess.Popen([engine/'python/bin/python3.11','-I','-B',engine/'start.py','--data-dir',home/'drafts','--registry',engine/'registry.json'],env=env,cwd='/',stdin=subprocess.PIPE,stdout=subprocess.PIPE)
try:
 ready=json.loads(p.stdout.readline())
 print("ready",time.monotonic()-start,flush=True)
 def req(path,data=None):
    url="http://127.0.0.1:%d/api/v2/projects"%ready['port']+path
    with urllib.request.urlopen(urllib.request.Request(url,data=json.dumps(data).encode() if data else None,headers={"Authorization":"Bearer "+ready["token"],"Content-Type":"application/json"}),timeout=10) as f:return json.load(f)
 pid=req('',dict(videoPath=str(root/'input.mp4'),template=tpl,script='',autoStart=True))['project']['id']
 while time.monotonic()-start<480:
    result=req('/'+pid+'/status')
    if result['state'] in ('done','failed') and not result['alive']: break
    time.sleep(.5)
 print("result",result,"seconds",time.monotonic()-start,flush=True)
 assert result['state']=='done'
 print("export",req("/"+pid+"/export",dict(track="full",filename="LemonSmoke")),flush=True)
finally:
 p.stdin.close();p.wait(timeout=5);server.shutdown()
