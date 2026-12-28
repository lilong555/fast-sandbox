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
   s['objects'][name]={"endpoint":a.get("sandbox.opensandbox.io/endpoints"),"finalizers":o["metadata"].get("finalizers",[]),"ref":o["spec"].get("poolRef"),"template":bool(o["spec"].get("template")),"pods":alloc.get("pods") or [],"source":alloc.get("poolRef"),"ready":st.get("ready",0),"allocated":st.get("allocated",0),"phase":st.get("phase"),"deleting":bool(o["metadata"].get("deletionTimestamp"))}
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

def live(version):
 space("recovery-"+version)
 start(version)
 pool("src",4)
 members=["user-"+str(i) for i in range(4)]
 for key in members:submit('BatchSandbox',key,spec(image))
 def allready(s):
  return all(allocated(s,name) and s['objects'][name].get('endpoint') for name in members)
 first=until(allready)
 original={key:first['objects'][key]['pods'][0] for key in members}
 before={p:first['pods'][p] for p in original.values()}
 assert len(before)==4
 sample('first',before)
 for key in members[:3]:
  submit('BatchSandbox',key,spec(image))
 time.sleep(5)
 s=sample('reapply',before)
 assert all(s['objects'][k]['ref']=='*' and s['objects'][k]['template'] and s['objects'][k]['source']=='src' for k in members[:3])
 assert s['objects'][members[3]]['ref']=='src' and not s['objects'][members[3]]['template']
 assert allready(s)
 stop(); start(version)
 time.sleep(6)
 s=sample('after-restart',before)
 for i in range(4):submit('BatchSandbox','next-'+str(i),{'poolRef':'src','replicas':1})
 t=time.monotonic()
 results=[]
 for sec in [3,12,30]:
  time.sleep(max(0,t+sec-time.monotonic()))
  s=sample('demand',before,t)
  objs=s['objects']
  assert all(s['pods'].get(p)==uid for p,uid in before.items())
  assert all(objs[k]['pods']==[p] for k,p in original.items())
  reused=[]
  for name,obj in objs.items():
   if not name.startswith("next-") or not obj["pods"]:continue
   parent=next((k for k in members if obj['pods']==[original[k]]),None)
   if parent:
    reused.append(dict(before=parent,after=name,endpoint_equal=bool(obj.get('endpoint')) and obj['endpoint']==objs[parent]['endpoint']))
  emit("result",elapsed=round(time.monotonic()-t,2),reused=reused,control=members[-1],ready=sum(allocated(s,'next-'+str(i)) for i in range(4)))
  assert not any(record['before']==members[-1] for record in reused)
  if version=="recorded":assert not reused and not any(objs["next-"+str(i)]['pods'] for i in range(4))
  results.append(reused)
 if version=="recorded":
  k("delete",B,*members,"--wait=false")
  fresh=until(lambda s:all(k not in s['objects'] for k in members) and all(allocated(s,"next-"+str(i)) for i in range(4)))
  assert len(set(p for o in fresh['objects'].values() for p in o['pods']))==4
  assert not set(fresh['pods']).intersection(before)
  sample("handback",before)
  k('delete',B,'--all','--wait=false')
  until(lambda s:not s['objects'] and s['pools'].get("src")==[4,0])
  sample("refill",before)
  k('delete',P,'--all','--wait=false')
  until(lambda s:not s['pools'] and not s['allPods'])
 else:
  assert len(results[-1])==3,results
 emit("end",success=True)
try:live(os.environ['SCENARIO'])
finally:stop()
