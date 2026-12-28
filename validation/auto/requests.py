"""Auto-assignment, an operator upgrade, and reconciliation of unchanged manifests on Kind."""
from pathlib import Path
import os,json,time,subprocess as sp
root=Path(os.environ["RUNNER_TEMP"])
image=os.environ["PAUSE"]
B="batchsandboxes.sandbox.opensandbox.io"
P="pools.sandbox.opensandbox.io"
active=None
ns="default"
def k(*args,body=None):
 r=sp.run(['kubectl','-n',ns,'--request-timeout=15s',*args],input=json.dumps(body) if body else None,capture_output=True,text=True,timeout=25)
 if r.returncode: raise RuntimeError((args,r.stderr[:350]))
 return r.stdout
def emit(event,**data):
 print("POOL_CASE",json.dumps(dict(event=event,namespace=ns,**data),sort_keys=True),flush=True)
def start(version):
 global active
 with (root/"manager.log").open('a') as log:
  active=sp.Popen([str(root/("manager-"+version)),"--health-probe-bind-address=127.0.0.1:18333"],stdout=log,stderr=log)
 time.sleep(2)
 assert active.poll() is None
 emit("controller",version=version)
def stop():
 global active
 if active and active.poll() is None:active.terminate();active.wait(25)
 active=None
def submit(kind,name,spec):
 return k("apply","-f","-",body={"apiVersion":"sandbox.opensandbox.io/v1alpha1","kind":kind,"metadata":{"name":name,"namespace":ns},"spec":spec}).strip()
def tpl(ref):
 return {"spec":{"containers":[{"name":"main","image":ref,"imagePullPolicy":"IfNotPresent"}],"terminationGracePeriodSeconds":1}}
def spec(ref):
 return {"poolRef":"*","replicas":1,"template":tpl(ref)}
def read():
 assert active.poll() is None
 s={"objects":{},"pods":{},"pools":{}}
 for o in json.loads(k('get',B+','+P+',pods','-o','json'))['items']:
  name=o['metadata']['name']
  a=o['metadata'].get('annotations',{})
  st=o.get('status') or {}
  if o['kind']=='Pod':
   if any(c['type']=='Ready' and c['status']=='True' for c in st.get('conditions',[])) and not o['metadata'].get('deletionTimestamp'):
    s['pods'][name]=o['metadata']['uid']
  elif o['kind']=='Pool':
   s['pools'][name]=[st.get('available',0),st.get('allocated',0)]
  elif o['kind']=='BatchSandbox':
   alloc=json.loads(a.get('sandbox.opensandbox.io/alloc-status','{}'))
   s['objects'][name]={"ref":o["spec"].get("poolRef"),"template":bool(o["spec"].get("template")),"pods":alloc.get("pods") or [],"source":alloc.get("poolRef"),"ready":st.get("ready",0),"allocated":st.get("allocated",0),"phase":st.get("phase"),"deleting":bool(o["metadata"].get("deletionTimestamp"))}
 return s
def until(check,timeout=45):
 deadline=time.monotonic()+timeout
 while True:
  state=read()
  if check(state):return state
  if time.monotonic()>deadline:
   emit("timeout",state=state)
   raise RuntimeError("observation window exceeded")
  time.sleep(.5)
def allocated(state,name):
 data=state['objects'].get(name,{})
 return data.get('allocated')==1 and len(data['pods'])==1 and data['pods'][0] in state['pods']
def sample(label,prior=None,when=0):
 s=read()
 unique=[p for o in s['objects'].values() for p in o['pods']]
 emit(label,elapsed=round(time.monotonic()-when,2) if when else 0,retained=sum(s['pods'].get(p)==uid for p,uid in (prior or {}).items()),duplicates=len(unique)-len(set(unique)),state=s)
 return s
def pool(name,size):
 submit("Pool",name,dict(capacitySpec=dict(bufferMin=1,bufferMax=size,poolMin=size,poolMax=size),template=tpl(image)))
 until(lambda s:len(s["pods"])>=size and s['pools'].get(name)==[size,0])
def space(name):
 global ns
 ns=name
 k("create","ns",ns)
def patch(name,spec):
 k("patch",B,name,"--type=merge","-p",json.dumps({"spec":spec}))
def cleanup(size):
 k("delete",B,"--all","--wait=false")
 t=time.monotonic()
 for delay in (1,6,15):
  time.sleep(max(0,t+delay-time.monotonic()))
  s=sample("delete",when=t)
  if not s['objects'] and s['pools'].get("src")==[size,0]:break
 if not s['objects']:
  k("delete",P,"--all","--wait=false")
def upgrade():
 space("upgrade")
 start("base")
 pool("src",5)
 for i in ("old","reset","clear"):submit("BatchSandbox",i,spec(image))
 submit("BatchSandbox","no-match",spec("invalid.example/unavailable:empty"))
 until(lambda s:all(s["objects"].get(i,{}).get('ref')=='src' for i in ("old","reset","clear")))
 time.sleep(5)
 first=sample("main")
 assert all(not allocated(first,x) and first["objects"][x]['template'] for x in ('old','reset','clear'))
 stop();start('4286')
 submit('BatchSandbox','fresh',spec(image))
 submit('BatchSandbox','bare',{"replicas":1,"poolRef":"*"})
 until(lambda s:allocated(s,'fresh') and allocated(s,'bare'))
 state=sample('upgraded')
 assert not state['objects']['fresh']['template']
 assert state['objects']['no-match']['template'] and state['objects']['no-match']['ref']=='*'
 assert not allocated(state,"old")
 patch('reset',{'poolRef':'*'})
 until(lambda s:allocated(s,'reset'))
 time.sleep(3)
 patch('clear',{'template':None})
 t=time.monotonic()
 for delay in (2,8,20):
  time.sleep(max(0,t+delay-time.monotonic()))
  sample("recovery",when=t)
 stop();start('both')
 time.sleep(4);sample("upgraded-restart")
 patch("old",{"poolRef":"*"})
 until(lambda s:all(allocated(s,x) for x in ('old','fresh','bare','reset','clear')))
 sample("all-recovered")
 cleanup(5)
 stop()
def reapply(controller,slug,size):
 space(slug)
 start(controller)
 pool('src',size)
 for i in range(3):submit('BatchSandbox','live-'+str(i),spec(image))
 s=until(lambda s:all(allocated(s,'live-'+str(i)) for i in range(3)))
 original={d["pods"][0]:s["pods"][d["pods"][0]] for d in s['objects'].values()}
 sample('assigned',original)
 t=time.monotonic()
 for i in range(2):emit('same-apply',message=submit('BatchSandbox','live-'+str(i),spec(image)))
 for delay in (2,9):
  time.sleep(max(0,t+delay-time.monotonic()));sample('reapplied',original,t)
 stop();start(controller)
 time.sleep(5)
 sample('restarted',original,t)
 submit('BatchSandbox','next',{"replicas":1,"poolRef":"src"})
 time.sleep(7)
 sample('next',original,t)
 cleanup(size)
 stop()
try:
 upgrade()
 for version in ("4286","both"):
  for n in (3,5):
   reapply(version,"reapply-"+version+"-"+str(n),n)
finally:
 stop()
