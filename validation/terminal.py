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
 for n in cases:
  pool('a-'+n)
  pool('b-'+n)
 wait('warm',lambda s:len(s['pools'])==10 and all(v[0]==1 for v in s['pools'].values()))
 for n in cases:
  spec=dict(replicas=1,poolRef='a-'+n)
  if n in released:
   outcome=0 if n=='done' else 9
   spec.update(taskResourcePolicyWhenCompleted='Release',taskTemplate={'spec':{'process':{'command':['/bin/sh','-c','sleep 1; exit '+str(outcome)],'execMode':'Local'}}})
  create('BatchSandbox',n,spec)
 ready=wait('allocated',lambda s:all(s['bs'][n]['pods'] for n in cases))
 k('exec',ready['bs']['failed']['pods'][0],'--','touch','/tmp/stop')
 finished=wait('finished',lambda s:all(s['bs'][n]['handed'] for n in released) and s['bs']['failed']['phase']=='Failed' and s['bs']['done']['success']==1 and s['bs']['bad']['failed']==1)
 for n in cases:patch(n,'*' if n=='star' else 'b-'+n)
 edited=wait('edited',lambda s:all(b['gen']==b['observed'] and b['source']=='a-'+n for n,b in s['bs'].items()))
 for n in ['live','star']:
  row=json.loads(k('get','batchsandboxes',n,'-ojson'))
  print('WORKLOAD',json.dumps({'metadata':{key:row['metadata'].get(key) for key in ['generation','finalizers','annotations','name']},'status':row['status'],'spec':{'poolRef':row['spec']['poolRef']}}),flush=True)
 k('delete','pools',*['a-'+n for n in cases if n!='star'],'--wait=false')
 t=clock()
 wait('removed',lambda s:all('a-'+n not in s['pools'] for n in cases if n!='star') and s['bs']['live']['source']=='b-live')
 for i in (5,16,32):
  time.sleep(max(0,t+i-clock()))
  s=observe()
  log('after-'+str(i),s)
 print('TARGETS',json.dumps({n:s['pools']['b-'+n] for n in cases}),flush=True)
 assert s['bs']['live']['allocated']==1 and s['bs']['live']['source']=='b-live'
 if os.environ['SCENARIO']=='candidate':
  for n in ['done','bad','failed']:
   assert s['pools']['b-'+n]==[1,0] and s['bs'][n]['source']=='a-'+n,n
 k('delete','batchsandboxes','--all','--wait=false')
 wait('cleanup',lambda s:not s['bs'] and all(v==[1,0] for v in s['pools'].values()))
run()
