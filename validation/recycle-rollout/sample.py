"""Measure real BatchSandbox task releases across default Helm controller rollouts."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess as sp
import time
from pathlib import Path
import statistics

from scenario import kube, wait, observe, cases, warm, pools, sandboxes

ns='opensandbox-system'
dep='opensandbox-controller-manager'
release='sandbox'
clock=time.monotonic
first=clock()
run=int(os.environ['TRIAL'])
p=Path(os.environ['RUNNER_TEMP'])/'observed'
p.mkdir(exist_ok=True)
def log(what,**data):
    print('HELM',json.dumps(dict(event=what,elapsed=round(clock()-first,3),**data),sort_keys=True),flush=True)
def command(*args,timeout=120):
    proc=sp.run(args,capture_output=True,text=True,timeout=timeout)
    if proc.returncode:
        raise RuntimeError((args,proc.returncode,proc.stderr[-520:]))
    return proc.stdout
def cluster(*args):
    return command('kubectl','-n',ns,'--request-timeout=20s',*args)
def leader():
    v=json.loads(cluster('get','leases','-ojson'))
    return next((o['spec'].get('holderIdentity') or '' for o in v['items'] if o['metadata']['name']=='2fa1c467.opensandbox.io'),'')
def modify(new,rollback=False):
    if rollback:
        command('helm','rollback',release,'2','-n',ns)
    else:
        command('helm','upgrade','--install',release,'manifests/charts/controller','-n',ns,'--create-namespace',
            '--set','controller.image.repository=local/pool-controller','--set-string','controller.image.tag='+new)
    log('helm-return',target=new,rollback=rollback)
    cluster('rollout','status','deployment/'+dep,'--timeout=90s')
    deployment=json.loads(cluster('get','deploy',dep,'-ojson'))
    assert deployment['spec']['replicas']==1 and deployment['status']['readyReplicas']==1
    container=deployment['spec']['template']['spec']['containers'][0]
    assert container['image']=='local/pool-controller:'+new and '--leader-elect' in container['args']
    assert not any(x.startswith('--leader-elect-') for x in container['args'])
    for _ in range(100):
        who=leader()
        pods=json.loads(cluster('get','pods','-ojson'))['items']
        if who and any(o['spec']['containers'][0]['image']==container['image'] and who.startswith(o['metadata']['name']+'_') and not o['metadata'].get('deletionTimestamp') for o in pods):
            log('active',tag=new,owner=who)
            return who
        time.sleep(.35)
    raise RuntimeError(('No active lease for requested build',new,who))
def create(items):
    body=dict(apiVersion='v1',kind='List',items=items)
    kube('create','-f','-',body=body)
def resource(kind,name,spec):
    return dict(apiVersion='sandbox.opensandbox.io/v1alpha1',kind=kind,metadata=dict(name=name),spec=spec)
def make_pools():
    rows=[]
    for name in cases:
        app=dict(name='main',image='local/executor:real',imagePullPolicy='IfNotPresent',
                 command=['/usr/local/bin/task-executor'],readinessProbe=dict(tcpSocket=dict(port=5758),periodSeconds=1),
                 volumeMounts=[dict(name='store',mountPath='/var/lib/sandbox')])
        template=dict(metadata=dict(labels=dict(probe=name)),spec=dict(automountServiceAccountToken=False,
            containers=[app],volumes=[dict(name='store',emptyDir={})]))
        rows.append(resource('Pool',name,dict(template=template,capacitySpec=dict(poolMin=1,poolMax=1,bufferMin=1,bufferMax=1),
                                                recycleStrategy=dict(type='Restart'))))
    create(rows)
    wait('warm',warm)
def tasks(prefix):
    rows=[]
    for name in cases:
        process=dict(command=['sh','-c','mkdir /tmp/job-output && printf done > /tmp/job-output/status'],execMode='Local')
        spec=dict(poolRef=name,replicas=1,taskResourcePolicyWhenCompleted='Retain',taskTemplate=dict(spec=dict(process=process)))
        rows.append(resource('BatchSandbox',prefix+name,spec))
    create(rows)
    def fins(o):
        return len(o['batch'])==len(cases) and all(b['success']+b['failed']==1 and len(b['pods'])==1 and not b['returned'] for b in o['batch'].values())
    return wait(prefix+'done',fins,185)
def remove_at(batch,at):
    time.sleep(max(0,at-clock()))
    now=clock()
    kube('delete',sandboxes,batch,'--wait=false')
    return now,clock()
def roundtrip(label,old,new,rollback=False):
    make_pools()
    before=tasks('job-')
    assert all(b['success']==1 for b in before['batch'].values())
    for b in before['batch'].values():
        original=before['pods'][b['pods'][0]]
        assert original['ready'] and not original['record'] and original['n']==0
    prior=leader()
    assert prior
    start=clock()
    times=lambda:round(clock()-start,3)
    timeline=[]
    result={}
    log('begin',kind=label,old=old,new=new,leader=prior,t=round(start-first,3))
    with ThreadPoolExecutor(22) as workers:
        update=workers.submit(modify,new,rollback)
        dels={name:workers.submit(remove_at,'job-'+name,start+(.2 if run==1 else .65)+i*1.05) for i,name in enumerate(cases)}
        prev=None
        while True:
            ts=times()
            obs=observe()
            who=leader()
            te=times()
            series={}
            for name in cases:
                ref=before['batch'][name]
                pod=ref['pods'][0]
                cur=obs['pods'].get(pod,{})
                b=obs['batch'].get(name,{})
                assert not b or b['uid']==ref['uid']
                series[name]=[b.get('deleting'),b.get('returned'),cur.get('record'),cur.get('n'),cur.get('ready'),cur.get('cid'),obs['pools'].get(name)]
                if name in result or not dels[name].done():
                    continue
                sent,ack=dels[name].result()
                if not b and obs['pools'].get(name)==[1,0] and any(v['ready'] and v['pool']==name for v in obs['pods'].values()):
                    same=cur.get('uid')==before['pods'][pod]['uid']
                    result[name]=dict(sent_s=round(sent-start,3),ack_s=round(ack-start,3),free_s=te,elapsed_s=round(te-(sent-start),3),
                                      pod=pod,batch_uid=ref['uid'],same_pod=same,record=cur.get('record'),restarts=cur.get('n'))
            if prev!=(who,series):
                timeline.append(dict(from_s=ts,to_s=te,lease=who,rows=series))
                prev=(who,series)
            if update.done():update.result()
            if warm(obs) and len(result)==len(cases):
                break
            if te>225:
                log('timed-out',kind=label,pools=obs['pools'],batch=obs['batch'])
                raise TimeoutError(label)
            time.sleep(.12)
        next_leader=update.result()
    assert prior!=next_leader
    (p/(label+'.json')).write_text(json.dumps(dict(old_leader=prior,new_leader=next_leader,samples=timeline,summary=result),indent=1)+'\n')
    for name,row in result.items():
        trail=[]
        for event in timeline:
            state=event['rows'][name]
            v=[state[0],state[2],state[3],state[4],state[6]]
            if not trail or trail[-1][1:]!=v:
                trail.append([event['to_s']]+v)
        row['trail']=trail
        log('release',kind=label,pool=name,**row)
    retry=tasks('follow-')
    reused=sum(retry['batch'][n]['pods']==before['batch'][n]['pods'] for n in cases)
    successful=sum(v['success'] for v in retry['batch'].values())
    kube('delete',sandboxes,'--all','--wait=false')
    wait('reusable',warm,235)
    kube('delete',pools,'--all','--wait=false')
    wait('empty',lambda o:not any(o.values()),145)
    elapsed=[r['elapsed_s'] for r in result.values()]
    log('summary',kind=label,old=old,new=new,rollback=rollback,n=len(result),prior=prior,after=next_leader,
        median=statistics.median(elapsed),longest=max(elapsed),duplicates=sum((r['restarts'] or 0)>1 for r in result.values()),
        replaced=sum(not r['same_pod'] for r in result.values()),followup_passed=successful,followup_reused=reused,samples=len(timeline),clean=True)
def main():
    assert os.environ.get('GITHUB_ACTIONS')=='true' and kube('config','current-context').strip()=='kind-kind'
    cases.clear()
    cases.update({f'pool-{i:02d}':(1,1,'Retain') for i in range(16)})
    log('install',trial=run)
    modify('main-a')
    try:
        roundtrip('control-main','main-a','main-b')
        roundtrip('upgrade','main-b','pr-a')
        roundtrip('control-pr','pr-a','pr-b')
        roundtrip('rollback','pr-b','main-b',True)
        hist=json.loads(command('helm','history',release,'-n',ns,'-o','json'))
        assert len(hist)==5
        log('history',revisions=[[r['revision'],r['status'],r['description']] for r in hist])
    finally:
        command('helm','uninstall',release,'-n',ns,'--wait','--timeout','90s')
    assert not any(observe().values())
    log('complete',trial=run)
if __name__=='__main__':
    main()
