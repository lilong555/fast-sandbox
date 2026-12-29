"""Compare completed Restart cycles with fixed and unique BatchSandbox names."""
import json
import os
from pathlib import Path
import subprocess as sp
import time

work=Path(os.environ['RUNNER_TEMP'])
build=os.environ['SCENARIO']
start=time.monotonic()
manager=None
batch='batchsandboxes.sandbox.opensandbox.io'
pools='pools.sandbox.opensandbox.io'
plan={'fixed-a':(1,1),'fixed-b':(1,1),'fixed-c':(1,1),'fixed-full':(3,3),'fixed-part':(3,1),
      'unique-a':(1,1),'unique-b':(1,1),'delete':(1,1)}
seen=set()
def k(*args,body=None):
    r=sp.run(['kubectl','-n','default','--request-timeout=20s',*args],input=json.dumps(body) if body else None,capture_output=True,text=True,timeout=45)
    if r.returncode: raise RuntimeError((args,r.stderr[:250]))
    return r.stdout
def log(stage,**data):
    print('CYCLE',json.dumps(dict(stage=stage,build=build,s=round(time.monotonic()-start,3),**data),sort_keys=True),flush=True)
def run(version="manager"):
    global manager
    with (work/'manager.log').open('a') as dest:
        manager=sp.Popen([str(work/version),'--health-probe-bind-address=127.0.0.1:18334'],stdout=dest,stderr=dest)
    log('manager',pid=manager.pid)
def stop():
    if manager and manager.poll() is None:
        manager.terminate()
        manager.wait(18)
def make(kind,name,spec):
    k('apply','-f','-',body=dict(apiVersion='sandbox.opensandbox.io/v1alpha1',kind=kind,metadata=dict(name=name),spec=spec))
def state():
    assert manager.poll() is None
    s={'pods':{},'batches':{},'pools':{}}
    for obj in json.loads(k('get',pools+','+batch+',pods','-o','json'))['items']:
        meta=obj['metadata']; name=meta['name']; st=obj.get('status',{}); ann=meta.get('annotations',{})
        if obj['kind']=='Pool':
            s['pools'][name]=[st.get('available',0),st.get('allocated',0)]
        elif obj['kind']=='BatchSandbox':
            alloc=json.loads(ann.get('sandbox.opensandbox.io/alloc-status','{}'))
            s['batches'][obj['spec']['poolRef']]=dict(name=name,uid=meta['uid'],pods=alloc.get('pods') or [],phase=st.get('phase'))
        elif obj['kind']=='Pod' and 'cycle' in meta.get('labels',{}):
            cs=(st.get('containerStatuses') or [{}])[0]
            rec=json.loads(ann.get('sandbox.opensandbox.io/restart-record','{}'))
            s['pods'][name]=dict(pool=meta['labels']['cycle'],uid=meta['uid'],ready=bool(cs.get('ready')) and not meta.get('deletionTimestamp'),
                count=cs.get('restartCount',0),container=cs.get('containerID'),previous=rec.get('containers',{}).get('app'),record=rec.get('id'),attempt=rec.get('retryCount'))
    return s
def wait(stage,fn,seconds=150):
    end=time.monotonic()+seconds
    while True:
        s=state()
        if fn(s):log(stage,**s);return s
        if time.monotonic()>end:log('timeout-'+stage,**s);raise RuntimeError(stage)
        time.sleep(.4)
def ready(s):
    return not s['batches'] and all(s['pools'].get(p)==[n,0] and sum(v['pool']==p and v['ready'] for v in s['pods'].values())==n for p,(n,_) in plan.items())
def cycle(i):
    for p,(n,num) in plan.items():
        name='job-'+p
        if p.startswith('unique') or (i==3 and p!='delete'):name+='-'+str(i)
        make('BatchSandbox',name,dict(poolRef=p,replicas=num))
    def allocated(s):
        return all(s['pools'].get(p)==[n-num,num] and p in s['batches'] and s['batches'][p]['phase']=='Succeed' and
            len(s['batches'][p]['pods'])==num and all(s['pods'].get(pod,{}).get('ready') for pod in s['batches'][p]['pods']) for p,(n,num) in plan.items())
    before=wait('allocated-'+str(i),allocated)
    fresh={b['uid'] for b in before['batches'].values()}
    assert len(fresh)==len(plan) and not seen.intersection(fresh)
    seen.update(fresh)
    time.sleep(1.5)
    k('delete',batch,'--all','--wait=false')
    t=time.monotonic()
    first={}
    outcome=wait('released-'+str(i),lambda s:track(s,t,first) and ready(s))
    stats={}
    for p,b in before['batches'].items():
        rows=[]
        for name in b['pods']:
            prior=before['pods'][name]; cur=outcome['pods'].get(name,{})
            recycled=cur.get('uid')!=prior['uid'] or cur.get('container')!=prior['container']
            rows.append(dict(pod=name,uid=prior['uid'],prior=prior['count'],count=cur.get('count'),new_runtime=recycled,
                record_before=prior.get('record'),record_after=cur.get('record'),previous_container_is_current=prior['container']==cur.get('previous')))
        stats[p]=dict(uid=b['uid'],name=b['name'],first_available=first[p],records=rows)
        assert all(r['new_runtime'] for r in rows),(p,rows)
        if p!='delete':
            if build!='upgrade' or i!=1:
                assert all(r['record_after']==b['name']+'/'+b['uid'] for r in rows)
            assert all(r['count']==r['prior']+1 for r in rows),(p,rows)
    log('cycle',index=i,summary=stats)
    return outcome
def track(s,t,first):
    for p,(size,_) in plan.items():
        if p not in s['batches'] and s['pools'].get(p)==[size,0]:
            first.setdefault(p,round(time.monotonic()-t,3))
    return len(first)==len(plan)
def main():
    assert os.environ.get('GITHUB_ACTIONS')=='true' and k('config','current-context').strip()=='kind-kind'
    run("before" if build=="upgrade" else "manager")
    for p,(n,_) in plan.items():
        app=dict(name='app',image='busybox:1.37.0',imagePullPolicy='IfNotPresent',command=['/bin/sh','-c',"trap 'exit 0' TERM; while :; do sleep 0.2; done"])
        template=dict(metadata=dict(labels=dict(cycle=p)),spec=dict(automountServiceAccountToken=False,terminationGracePeriodSeconds=1,containers=[app]))
        make('Pool',p,dict(template=template,capacitySpec=dict(poolMin=n,poolMax=n,bufferMin=1,bufferMax=n),recycleStrategy=dict(type="Delete" if p=='delete' else "Restart")))
    wait('warm',ready)
    cycle(1)
    stop()
    run()
    time.sleep(5)
    wait('restart-before-second',ready)
    second=cycle(2)
    stop()
    run()
    time.sleep(36)
    settled=wait('settled',ready)
    unchanged=sum(x['container']==settled['pods'].get(n,{}).get('container') for n,x in second['pods'].items())
    log('stable-containers',unchanged=unchanged,total=len(second['pods']))
    cycle(3)
    k('delete',pools,'--all','--wait=false')
    wait('clean',lambda s:not any(s.values()))
if __name__=='__main__':
    try:main()
    finally:stop()
