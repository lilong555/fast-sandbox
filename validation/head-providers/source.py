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
from opensandbox_server.config import KubernetesRuntimeConfig
from opensandbox_server.services.k8s.batchsandbox_provider import BatchSandboxProvider
from opensandbox_server.services.k8s.client import K8sClient
from opensandbox_server.services.k8s.workload_mapper import _build_sandbox_from_workload
from copy import deepcopy
from statistics import median
class Observed(K8sClient):
 calls=0
 def read_pod(self,*a,**kw):
  self.calls+=1
  return super().read_pod(*a,**kw)
 def get_custom_object(self,*a,**kw):
  self.calls+=1
  return super().get_custom_object(*a,**kw)
client=Observed(KubernetesRuntimeConfig(kubeconfig_path=str(Path.home()/'.kube/config')))
provider=BatchSandboxProvider(client)
def get(name):
 return json.loads(k('get','batchsandboxes',name,'-ojson'))
def mapped(row):
 r=_build_sandbox_from_workload(row,provider).allocation
 return r.pool_ref if r else None
def sample(label,rows,expected,rounds=10):
 startcalls=client.calls
 ms=[]
 for _ in range(rounds):
  t=clock()
  actual=[mapped(row) for row in rows]
  ms.append(round((clock()-t)*1000,3))
  assert actual==expected,(actual,expected)
 print('MAPPED',json.dumps(dict(label=label,results=actual,total=len(rows)*rounds,reads=client.calls-startcalls,per_batch_ms=ms,median=median(ms))))
def cached(plural,name,check):
 t=clock()
 obj=None
 while clock()-t<25:
  obj=client.get_cached_custom_object("sandbox.opensandbox.io","v1alpha1","default",plural,name)
  if obj and check(obj):
   print('CACHED',json.dumps(dict(plural=plural,name=name,uid=obj['metadata']['uid'],observed=obj['metadata']['resourceVersion'],elapsed=round(clock()-t,4))),flush=True)
   return obj
  time.sleep(.08)
 raise RuntimeError((plural,name,'informer does not contain the expected generation'))

def experiment():
 for n in ['source','target','other']:
  pool(n)
 wait('warm',lambda s:len(s['pools'])==3 and all(v==[1,0] for v in s['pools'].values()))
 create('BatchSandbox','a',dict(replicas=1,poolRef='source'))
 wait('reserved',lambda s:s['bs']['a']['phase']=='Succeed')
 same=get('a')
 provider._ensure_pool_ref_exists('source','default')
 provider.get_workload('a','default')
 first=cached('pools','source',lambda obj: True)
 cached('batchsandboxes','a',lambda obj:obj['metadata']['uid']==same['metadata']['uid'] and obj.get('status',{}).get('phase')=='Succeed')
 assert len(client._informers)==2
 sample('same',[same]*10,['source']*10)
 patch('a','target')
 wait('observed',lambda s:s['bs']['a']['gen']==s['bs']['a']['observed'] and s['bs']['a']['spec']=='target')
 after=get('a')
 sample('changed',[after],['source'])
 row=cached('batchsandboxes','a',lambda obj:obj.get('status',{}).get('observedGeneration')==after['metadata']['generation'])
 sample('informer-edited',[row],['source'])
 assert mapped(provider.get_workload('a','default'))=='source'
 stale=deepcopy(after)
 stale['status']['observedGeneration']-=1
 count=deepcopy(after)
 count['status']['allocated']=0
 release=deepcopy(after)
 ann=release['metadata']['annotations']
 ann[prefix+'alloc-release']=json.dumps(dict(pods=json.loads(ann[prefix+'alloc-status'])['pods']))
 sample('unconfirmed',[stale,count,release],[None]*3)
 wrong=deepcopy(after)
 ann=wrong['metadata']['annotations']
 ann[prefix+'alloc-status']=json.dumps(dict(json.loads(ann[prefix+'alloc-status']),poolRef='other'))
 sample('wrong-owner',[wrong],[None])
 patch('a','*')
 wait('wildcard',lambda s:s['bs']['a']['gen']==s['bs']['a']['observed'] and s['bs']['a']['spec']=='*')
 star=get('a')
 sample('wildcard',[star],['source'])
 sample('mixed',[same]*9+[star],['source']*10)
 sample('repeated',[star]*10,['source']*10)
 patch('a','target')
 wait('back',lambda s:s['bs']['a']['gen']==s['bs']['a']['observed'] and s['bs']['a']['spec']=='target')
 k('delete','pools','source','--wait=true')
 wait('switched',lambda s:s['bs']['a']['source']=='target' and s['bs']['a']['phase']=='Succeed')
 sample('removed',[after,get('a')],[None,'target'])
 pool('source')
 wait('replacement',lambda s:s['pools'].get('source')==[1,0])
 renewed=cached('pools','source',lambda obj:obj['metadata']['uid']!=first['metadata']['uid'])
 assert renewed['metadata']['uid']!=first['metadata']['uid']
 sample('recreated',[after,star,get('a')],[None,None,'target'])
 assert len(client._informers)==2
 k('delete','batchsandboxes','a','--wait=false')
 wait('cleanup',lambda s:not s['bs'] and all(v==[1,0] for v in s['pools'].values()))
 k('delete','pools','--all','--wait=false')
 wait('all-clean',lambda s:not any(s.values()))
assert os.environ.get("GITHUB_ACTIONS")=="true" and k("config","current-context").strip()=="kind-kind"
try:
 experiment()
finally:
 client.stop_informers()
 assert not client._informers
 print('STOPPED informer registry empty')
