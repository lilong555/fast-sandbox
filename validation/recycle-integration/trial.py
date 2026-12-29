"""Check ongoing restart bookkeeping while changing controller versions in Kind."""
import json
import os
from pathlib import Path
import subprocess as sp
import time

work=Path(os.environ['RUNNER_TEMP'])
build='setup'
start=time.monotonic()
manager=None
batch='batchsandboxes.sandbox.opensandbox.io'
pools='pools.sandbox.opensandbox.io'
def k(*args,body=None):
    r=sp.run(['kubectl','-n','default','--request-timeout=20s',*args],input=json.dumps(body) if body else None,capture_output=True,text=True,timeout=45)
    if r.returncode: raise RuntimeError((args,r.stderr[:250]))
    return r.stdout
def log(stage,**data):
    print('CYCLE',json.dumps(dict(stage=stage,build=build,s=round(time.monotonic()-start,3),**data),sort_keys=True),flush=True)
def run(version):
    global manager
    with (work/'manager.log').open('a') as dest:
        manager=sp.Popen([str(work/version),'--health-probe-bind-address=127.0.0.1:18334'],stdout=dest,stderr=dest)
    log('manager',pid=manager.pid,version=version)
def stop():
    if manager and manager.poll() is None:
        manager.terminate()
        manager.wait(18)
def make(kind,name,spec):
    k('apply','-f','-',body=dict(apiVersion='sandbox.opensandbox.io/v1alpha1',kind=kind,metadata=dict(name=name),spec=spec))
def state():
    if manager is not None:
        assert manager.poll() is None
    s={'pods':{},'batches':{},'pools':{}}
    for obj in json.loads(k('get',pools+','+batch+',pods','-o','json'))['items']:
        meta=obj['metadata']; name=meta['name']; st=obj.get('status',{}); ann=meta.get('annotations',{})
        if obj['kind']=='Pool':
            s['pools'][name]=[st.get('available',0),st.get('allocated',0)]
        elif obj['kind']=='BatchSandbox':
            alloc=json.loads(ann.get('sandbox.opensandbox.io/alloc-status','{}'))
            s['batches'][obj['spec']['poolRef']]=dict(name=name,uid=meta['uid'],pods=alloc.get('pods') or [],phase=st.get('phase'),released=json.loads(ann.get('sandbox.opensandbox.io/alloc-released','{}')).get('pods') or [],deleting=bool(meta.get('deletionTimestamp')))
        elif obj['kind']=='Pod' and 'cycle' in meta.get('labels',{}):
            cs=(st.get('containerStatuses') or [{}])[0]
            rec=json.loads(ann.get('sandbox.opensandbox.io/restart-record','{}'))
            s['pods'][name]=dict(pool=meta['labels']['cycle'],uid=meta['uid'],ready=bool(cs.get('ready')) and not meta.get('deletionTimestamp'),
                batch_uid=rec.get('sandboxUID'),count=cs.get('restartCount',0),container=cs.get('containerID'),previous=rec.get('containers',{}).get('app'),record=rec.get('id'),attempt=rec.get('retryCount'))
    return s
def wait(stage,fn,seconds=150):
    end=time.monotonic()+seconds
    while True:
        s=state()
        if fn(s):log(stage,**s);return s
        if time.monotonic()>end:log('timeout-'+stage,**s);raise RuntimeError(stage)
        time.sleep(.4)
def scenarios(first,second,tag):
    global build, manager
    build=tag
    run(first)
    n=3
    source='slots'
    app=dict(name='app',image='busybox:1.37.0',imagePullPolicy='IfNotPresent',
             command=['sh','-c',"trap 'sleep 6; exit 0' TERM; while :; do sleep 0.2; done"],
             volumeMounts=[dict(name='events',mountPath='/events')])
    template=dict(metadata=dict(labels=dict(cycle=source)),spec=dict(automountServiceAccountToken=False,
             terminationGracePeriodSeconds=2,containers=[app],volumes=[dict(name='events',emptyDir={})]))
    spec=dict(template=template,capacitySpec=dict(poolMin=n,poolMax=n,bufferMin=1,bufferMax=n),recycleStrategy=dict(type='Restart'))
    config=dict(restartCommand=['sh','-c','date +%s >> /events/attempts; kill 1'])
    k('apply','-f','-',body=dict(apiVersion='sandbox.opensandbox.io/v1alpha1',kind='Pool',
         metadata=dict(name=source,annotations={'sandbox.opensandbox.io/restart-config':json.dumps(config)}),spec=spec))
    def idle(s):
        return not s['batches'] and s['pools'].get(source)==[n,0] and len(s['pods'])==n and all(p['ready'] for p in s['pods'].values())
    def assigned(s):
        work=s['batches'].get(source,{})
        return s['pools'].get(source)==[0,n] and work.get('phase')=='Succeed' and len(work.get('pods',[]))==n
    wait('warm',idle)
    make('BatchSandbox','task',dict(poolRef=source,replicas=n))
    bound=wait('bound',assigned)
    time.sleep(1.2)
    t=time.monotonic()
    k('delete',batch,'task','--wait=false')
    pending=wait('pending',lambda s:len(s['pods'])==n and all(p['attempt']==1 and p['previous']==p['container'] for p in s['pods'].values()),45)
    stop()
    manager=None
    old=time.monotonic()
    if tag.endswith('-ready'):
        # The first command completed while the controller was absent. No release has been persisted yet.
        def restarted(s):
            return len(s['pods'])==n and all(p['count']==1 and p['ready'] and p['previous']!=p['container'] for p in s['pods'].values())
        back=wait('kubelet-ready',restarted,60)
        assert back['batches'][source]['uid']==bound['batches'][source]['uid']
        assert back['batches'][source]['deleting'] and not back['batches'][source]['released']
        assert back['pools'][source][0]==0
    log('starting-next',delay_s=round(time.monotonic()-old,3))
    run(second)
    time.sleep(3)
    during=state()
    log('recovered',**during)
    settled=wait('released',idle,115)
    first_finished=time.monotonic()
    def hits(name):
        return [int(line) for line in k('exec',name,'--','cat','/events/attempts').splitlines()]
    rows={}
    for name,prior in bound['pods'].items():
        x=settled['pods'][name]
        assert x['uid']==prior['uid'] and x['count']>=prior['count']+1
        times=hits(name)
        rows[name]=dict(attempts=len(times),times=times,gaps=[b-a for a,b in zip(times,times[1:])],before=pending['pods'][name]['record'],after=x['record'],count=x['count'])
    log('outcome',switch_s=round(old-t,3),until_free_s=round(first_finished-t,3),rows=rows)
    make('BatchSandbox','next-job',dict(poolRef=source,replicas=n))
    again=wait('reassigned',assigned)
    assert again['batches'][source]['uid']!=bound['batches'][source]['uid']
    time.sleep(1.2)
    k('delete',batch,'next-job','--wait=false')
    done=wait('next-release',idle,125)
    data={}
    for name,prev in rows.items():
        now=done['pods'].get(name)
        if not now or now['uid']!=bound['pods'][name]['uid']:
            data[name]=dict(replaced=True)
            continue
        times=hits(name)[prev['attempts']:]
        data[name]=dict(extra_exec=len(times),extra_restart=now['count']-prev['count'],times=times)
        assert data[name]['extra_restart']>=1
    log('next-outcome',rows=data)
    k('delete',pools,source,'--wait=false')
    wait('clean',lambda s:not any(s.values()))
    stop()
if __name__=='__main__':
    assert os.environ.get('GITHUB_ACTIONS')=='true' and k('config','current-context').strip()=='kind-kind'
    try:
        old = os.environ['OLD']
        new = os.environ['NEW']
        for case in [(old,old,'steady-ready'), (new,new,'steady-new-ready'),
                     (old,new,'upgrade-early'), (new,old,'rollback-early'),
                     (old,new,'upgrade-ready'), (new,old,'rollback-ready')]:
            scenarios(*case)
    finally:
        stop()
