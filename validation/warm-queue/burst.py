"""Exercise a warm burst and wait for reconciliation and cleanup in one-node Kind."""
import concurrent.futures as futures
import http.client,json,os,re,statistics,subprocess as sp,time
from pathlib import Path
ROOT=Path(os.environ["RUNNER_TEMP"])
S,D=28,20
clock=time.monotonic
EXT='/apis/extensions.agents.x-k8s.io/v1beta1/namespaces/'
CORE='/apis/agents.x-k8s.io/v1beta1/namespaces/'
POD='/api/v1/namespaces/'
ns=''
def api(path,body=None):
 conn=http.client.HTTPConnection('127.0.0.1',18009,timeout=22)
 try:
  conn.request("GET" if body is None else "POST",path,None if body is None else json.dumps(body),{"Content-Type":"application/json"})
  resp=conn.getresponse();data=json.loads(resp.read())
  if resp.status not in (200,201):raise RuntimeError((path,resp.status,data.get('message','')[:400]))
  return data
 finally:conn.close()
def make(kind,name,spec):
 return api(EXT+ns+'/'+kind.lower()+'s',dict(apiVersion='extensions.agents.x-k8s.io/v1beta1',kind=kind,metadata=dict(name=name,namespace=ns),spec=spec))['metadata']['uid']
def send(name):
 t=clock();uid=make("SandboxClaim",name,{"warmPoolRef":{"name":"agents"}})
 return uid,round((clock()-t)*1000,2)
def get(kind,group=EXT):return api(group+ns+'/'+kind)['items']
def uid(o):return o['metadata']['uid']
def owner(o):return next((r['uid'] for r in o['metadata'].get('ownerReferences',[]) if r.get('controller')),None)
def ready(o):return any(c['type']=='Ready' and c['status']=='True' for c in o.get('status',{}).get('conditions',[])) and not o['metadata'].get('deletionTimestamp')
def wait(test,msg,timeout=130):
 end=clock()+timeout
 while clock()<end:
  if observer.poll()!=None:raise RuntimeError("manager exited")
  r=test()
  if r:return r
  time.sleep(.18)
 raise RuntimeError(msg)
def summarize(a):
 if not a:return None
 a=sorted(a);return {'median':round(statistics.median(a),2),'p95':round(a[(len(a)*95+99)//100-1],2),'max':round(max(a),2)}
def execute(variant,trial):
 global ns,observer
 ns=f'test-{trial}-{variant}'
 sp.run(['kubectl','create','ns',ns],check=True)
 strategy="OnReplenish" if variant in ('main','selector') else "RollingUpdate"
 log=ROOT/(ns+'.log')
 with log.open('w') as f:
  observer=sp.Popen([str(ROOT/('manager-'+variant)),'--extensions=true','--leader-elect=false'],stdout=f,stderr=sp.STDOUT)
 try:
  app=dict(name='agent',image='busybox:1.37.0',imagePullPolicy='IfNotPresent',command=['sh','-c','exec sleep 1800'])
  if trial==2:app['env']=[dict(name='SETTING_%d'%i,value='set-%02d-'%i+'v'*60) for i in range(60)]
  spec=dict(podTemplate=dict(spec=dict(containers=[app],terminationGracePeriodSeconds=1)))
  make('SandboxTemplate','agent',spec)
  pid=make('SandboxWarmPool','agents',dict(replicas=S,sandboxTemplateRef=dict(name='agent'),updateStrategy=dict(type=strategy)))
  def steady():
   sb={uid(s):s['metadata']['name'] for s in get('sandboxes',CORE) if owner(s)==pid and ready(s) and s.get('status',{}).get('podIPs')}
   if len(sb)!=S:return
   pods={owner(p):uid(p) for p in get('pods',POD) if ready(p)}
   if all(k in pods for k in sb):return {k:pods[k] for k in sb}
  original=wait(steady,'initial warm pool')
  time.sleep(.65)
  with futures.ThreadPoolExecutor(max_workers=D) as workers:
   t=clock()
   submitted=list(workers.map(send,['use-'+str(i) for i in range(D)]))
   post_ms=round((clock()-t)*1000,2)
  ids={s[0] for s in submitted}
  def assigned():
   claims=get('sandboxclaims')
   return len(claims)==D and all(ready(x) for x in claims)
  wait(assigned,'all claims ready')
  ready_ms=round((clock()-t)*1000,2)
  adopted={owner(o):uid(o) for o in get('sandboxes',CORE) if owner(o) in ids and ready(o)}
  pods={owner(o):uid(o) for o in get('pods',POD) if ready(o)}
  assert set(adopted)==ids and len(set(adopted.values()))==D,adopted
  warm=sum(x in original and original[x]==pods.get(x) for x in adopted.values())
  wait(steady,'waiting for refill')
  lines=re.findall(r'^QMEASURE (\S+) (\S+) (\d+) (\d+) (\d+) (\d+) (true|false)$',log.read_text(errors='replace'),re.M)
  assert len(lines)>=D, (len(lines),log.read_text(errors='replace')[-400:])
  summary=dict(version=variant,trial=trial,namespace=ns,strategy=strategy,template_bytes=len(json.dumps(spec)),claims=D,pool=S,
   post_ms=post_ms,ready_ms=ready_ms,refill_ms=round((clock()-t)*1000,2),same_pod=warm,distinct=len(set(adopted.values())),
   pops=len(lines),picks=sum(int(x[3]) for x in lines),callback_us=summarize([int(x[4])/1000 for x in lines]),pop_us=summarize([int(x[5])/1000 for x in lines]))
  print('SELECTION',json.dumps(summary),flush=True)
  print('POP_EVENTS', json.dumps(lines),flush=True)
  assert warm==D
  sp.run(['kubectl','-n',ns,'delete','sandboxwarmpools,sandboxclaims','--all','--wait=false'],check=True,stdout=sp.DEVNULL)
  wait(lambda: all(not get(k,g) for k,g in [('sandboxclaims',EXT),('sandboxwarmpools',EXT),('sandboxes',CORE),('pods',POD)]),'cleanup')
  sp.run(['kubectl','-n',ns,'delete','sandboxtemplates','--all','--timeout=45s'],check=True,stdout=sp.DEVNULL)
  print('CLEAN',ns,'no pools, claims, sandboxes or pods',flush=True)
 except Exception:
  sp.run(['kubectl','-n',ns,'get','sandboxwarmpools,sandboxtemplates,sandboxes,sandboxclaims,pods','-o','wide'])
  print(log.read_text(errors='replace')[-1700:],flush=True)
  raise
 finally:
  if observer.poll()==None:observer.terminate();observer.wait(35)
  sp.run(['kubectl','delete','ns',ns,'--wait=false'],check=True,stdout=sp.DEVNULL)
if __name__=='__main__':
 seq=['main','selector','rolling','paired','outside']
 for trial,order in [(1,seq),(2,seq[::-1])]:
  for version in order:execute(version,trial)
