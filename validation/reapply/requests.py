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
 s={"allPods":{},"objects":{},"pods":{},"pools":{}}
 for o in json.loads(k('get',B+','+P+',pods','-o','json'))['items']:
  name=o['metadata']['name']
  a=o['metadata'].get('annotations',{})
  st=o.get('status') or {}
  if o['kind']=='Pod':
   s['allPods'][name]={'uid':o['metadata']['uid'],'deleting':bool(o['metadata'].get('deletionTimestamp')),'owners':[r['name'] for r in o['metadata'].get('ownerReferences',[])]}
   if any(c['type']=='Ready' and c['status']=='True' for c in st.get('conditions',[])) and not o['metadata'].get('deletionTimestamp'):
    s['pods'][name]=o['metadata']['uid']
  elif o['kind']=='Pool':
   s['pools'][name]=[st.get('available',0),st.get('allocated',0)]
  elif o['kind']=='BatchSandbox':
   alloc=json.loads(a.get('sandbox.opensandbox.io/alloc-status','{}'))
   s['objects'][name]={"finalizers":o["metadata"].get("finalizers",[]),"ref":o["spec"].get("poolRef"),"template":bool(o["spec"].get("template")),"pods":alloc.get("pods") or [],"source":alloc.get("poolRef"),"ready":st.get("ready",0),"allocated":st.get("allocated",0),"phase":st.get("phase"),"deleting":bool(o["metadata"].get("deletionTimestamp"))}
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

def workload(version,size):
 space(version+"-"+str(size))
 start(version)
 pool("src",size)
 coexisting=version in ("guard","pair")
 for i in range(3):
  submit("BatchSandbox","live-"+str(i),spec(image) if coexisting else {"poolRef":"src","replicas":1})
 state=until(lambda s:all(allocated(s,"live-"+str(i)) for i in range(3)))
 before={obj['pods'][0]:state['pods'][obj['pods'][0]] for obj in state['objects'].values()}
 sample("initial",before)
 t=time.monotonic()
 for i in range(2):emit("apply",message=submit("BatchSandbox","live-"+str(i),spec(image)))
 for offset in (2,9):
  time.sleep(max(0,t+offset-time.monotonic()))
  sample("edit",before,t)
 stop();start(version)
 time.sleep(6)
 sample("restart",before,t)
 submit('BatchSandbox','next',{"replicas":1,"poolRef":"src"})
 time.sleep(8)
 s=sample("next",before,t)
 if version in ("guard","candidate"):
  assert all(s['pods'].get(name)==uid for name,uid in before.items())
  assert all(s['objects']['live-'+str(i)]['pods']==state['objects']['live-'+str(i)]['pods'] for i in range(3))
  assert allocated(s,'next')==(size>3)
  assert all(allocated(s,'live-'+str(x)) for x in range(3))
  assert len({p for o in s['objects'].values() for p in o['pods']})==min(4,size)
  k('delete',B,'live-0','live-1','--wait=false')
  s=until(lambda s:all('live-'+str(i) not in s['objects'] for i in range(2)) and allocated(s,'next'))
  assert s['objects']['next']['pods'][0] not in before
  sample("handback",before,t)
 cleanup(size)
 if version in ("guard","candidate"):until(lambda s:not s['objects'])
 stop()
def removal(version):
 space(version+"-source")
 start(version)
 pool('src',3)
 for i in range(3):submit('BatchSandbox','live-'+str(i),spec(image))
 s=until(lambda s:all(allocated(s,'live-'+str(i)) for i in range(3)))
 before=s['pods']
 sample('first',before)
 for i in range(3):submit('BatchSandbox','live-'+str(i),spec(image))
 pool('replacement',4)
 time.sleep(3)
 s=sample('reapplied',before)
 assert all(s['pods'].get(name)==uid for name,uid in before.items())
 assert all(o['ref']=='*' and o['template'] and o['source']=='src' for o in s['objects'].values())
 t=time.monotonic()
 k('delete',P,'src','--wait=false')
 for sec in (.25,2,5,12):
  time.sleep(max(0,t+sec-time.monotonic()))
  s=sample("source-deleted",before,t)
  if all(allocated(s,x) and o['source']=='replacement' for x,o in s['objects'].items()):break
 stop();start(version)
 time.sleep(6)
 s=sample('after-source-restart',before,t)
 assert not (set(s['allPods']) & set(before))
 if version=='guard':
  assert len(s['objects'])==3 and len(set(p for o in s['objects'].values() for p in o['pods']))==3
  assert all(allocated(s,x) and o['source']=='replacement' and o['ref']=='replacement' and not o['template'] for x,o in s['objects'].items())
  assert s['pools']['replacement']==[1,3]
 k('delete',B,'--all','--wait=false')
 until(lambda x:not x['objects'] and x['pools'].get('replacement')==[4,0])
 sample("source-clean",when=t)
 k("delete",P,"--all","--wait=false")
 stop()
try:
 for v in ('live-only','guard'):
  removal(v)
 for v in ('candidate','guard','pair'):
  for count in (3,5):
   workload(v,count)
finally:
 stop()
