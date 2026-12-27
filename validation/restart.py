"""Measure Pool removal after actual task completion, Pod failure and live allocations."""
import os, time, json, subprocess
from pathlib import Path
from time import monotonic as clock
start=clock()
cases=['done','bad','failed','live','star']
released=cases[:2]
prefix='sandbox.opensandbox.io/'
def k(*args,body=None):
 return subprocess.check_output(['kubectl','-n','default',*args],text=True,input=json.dumps(body) if body else None,timeout=35)
def create(kind,name,spec):
 k('create','-f','-',body={'metadata':{'name':name},'apiVersion':'sandbox.opensandbox.io/v1alpha1','kind':kind,'spec':spec})
def patch(name,pool):
 k('patch','batchsandboxes',name,'--type=merge','-p',json.dumps({'spec':{'poolRef':pool}}))
def observe():
 result={'bs':{},'pools':{},'pods':{}}
 for obj in json.loads(k('get','batchsandboxes,pools,pods','-ojson'))['items']:
  meta=obj['metadata']; n=meta['name']; a=meta.get('annotations',{}); st=obj.get('status',{})
  if obj['kind']=='BatchSandbox':
   alloc=json.loads(a.get(prefix+'alloc-status','{}'))
   result['bs'][n]=dict(phase=st.get('phase'),success=st.get('taskSucceed'),failed=st.get('taskFailed'),pending=st.get('taskPending'),allocated=st.get('allocated'),spec=obj['spec'].get('poolRef'),source=alloc.get('poolRef'),pods=alloc.get('pods') or [],handed=json.loads(a.get(prefix+'alloc-released','{}')).get('pods') or [],gen=meta['generation'],observed=st.get('observedGeneration'),failedUIDs=st.get('failedPodUIDs',[]),ep=a.get(prefix+'endpoints'))
  if obj['kind']=='Pool':result['pools'][n]=[st.get('available',0),st.get('allocated',0)]
  if obj['kind']=='Pod' and meta.get('labels',{}).get('probe'):
   result['pods'][n]=[st.get('phase'),bool(meta.get('deletionTimestamp'))]
 return result
def log(tag,s):
 print(round(clock()-start,3),tag,json.dumps(s,sort_keys=True),flush=True)
def wait(tag,f,timeout=85):
 t=clock()
 while True:
  s=observe()
  if f(s):log(tag,s);return s
  if clock()-t>timeout:log('timeout-'+tag,s);raise RuntimeError(tag)
  time.sleep(.8)
def pool(name):
 c=dict(name='main',image='local/executor:probe',imagePullPolicy='IfNotPresent',command=['/usr/local/bin/task-executor'],readinessProbe={'tcpSocket':{'port':5758},'periodSeconds':1})
 if name=='a-failed':
  c.update(command=['/bin/sh','-c','until test -f /tmp/stop; do sleep 0.3; done; exit 11'])
  del c['readinessProbe']
 create('Pool',name,dict(capacitySpec=dict(bufferMin=1,bufferMax=1,poolMin=1,poolMax=1),template=dict(metadata=dict(labels={'probe':name}),spec=dict(containers=[c],restartPolicy='Never',terminationGracePeriodSeconds=1))))
def run():
 for n in ['normal','empty','retain','gone']:pool(n)
 wait('warm',lambda s:len(s['pools'])==4 and all(v==[1,0] for v in s['pools'].values()))
 for n in ['normal','empty','retain','gone']:
  spec=dict(replicas=1,poolRef=n,taskResourcePolicyWhenCompleted='Retain' if n=='retain' else 'Release',taskTemplate={'spec':{'process':{'command':['/bin/sh','-c','sleep 2; exit '+('9' if n=='empty' else '0')],'execMode':'Local'}}})
  create('BatchSandbox',n,spec)
 wait('finished',lambda s:all(b['failed']+b['success']==1 for b in s['bs'].values()) and len(s['bs'])==4 and all(s['bs'][n]['handed'] for n in ['normal','empty','gone']))
 k('delete','pools','gone','--wait=true')
 time.sleep(5)
 log('without-source',observe())
 k('delete','pod','pool-manager','--wait=true','--timeout=30s')
 k('run','pool-manager','--image=local/executor:probe','--restart=Never','--image-pull-policy=Never','--env=POD_NAMESPACE=default','--overrides={"spec":{"serviceAccountName":"pool-controller"}}','--command','--','/usr/local/bin/manager','--health-probe-bind-address=:18333')
 k('wait','pod/pool-manager','--for=condition=Ready','--timeout=30s')
 t=clock()
 for i in (3,12,30):
  time.sleep(max(0,t+i-clock()))
  log('restart-'+str(i),observe())
 k('delete','batchsandboxes','--all','--wait=false')
 wait('cleanup',lambda s:not s['bs'] and all(v==[1,0] for v in s['pools'].values()))
run()
