"""Run repeated local jobs through the real task executor in a disposable Kind cluster."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import time

start = time.monotonic()
build = os.environ['VARIANT']
pools = 'pools.sandbox.opensandbox.io'
sandboxes = 'batchsandboxes.sandbox.opensandbox.io'
cases = {
    'retained-a': (1, 1, 'Retain'),
    'retained-b': (1, 1, 'Retain'),
    'released': (1, 1, 'Release'),
    'full': (3, 3, 'Release'),
    'partial': (3, 1, 'Retain'),
    'unique': (1, 1, 'Release'),
    'delete': (1, 1, 'Release'),
}
def kube(*args, body=None):
    r = subprocess.run(['kubectl', '-n', 'default', '--request-timeout=20s', *args],
        text=True, input=json.dumps(body) if body else None, capture_output=True, timeout=55)
    if r.returncode:
        raise RuntimeError((args, r.stderr[:300]))
    return r.stdout

def report(stage, **fields):
    print('TASK', json.dumps(dict(stage=stage, build=build, s=round(time.monotonic()-start,3), **fields),
          sort_keys=True), flush=True)

def create(kind, name, spec):
    return kube('create', '-f', '-', body=dict(apiVersion='sandbox.opensandbox.io/v1alpha1', kind=kind,
                                                metadata=dict(name=name), spec=spec))

def observe():
    out = {'pods': {}, 'batch': {}, 'pools': {}}
    for obj in json.loads(kube('get', pools+','+sandboxes+',pods', '-ojson'))['items']:
        m = obj['metadata']
        ann = m.get('annotations', {})
        st = obj.get('status', {})
        name = m['name']
        if obj['kind'] == 'Pool':
            out['pools'][name] = [st.get('available',0), st.get('allocated',0)]
        if obj['kind'] == 'BatchSandbox':
            allocated = json.loads(ann.get('sandbox.opensandbox.io/alloc-status','{}'))
            handed = json.loads(ann.get('sandbox.opensandbox.io/alloc-released','{}'))
            out['batch'][obj['spec']['poolRef']] = dict(name=name, uid=m['uid'], pods=allocated.get('pods') or [],
                returned=handed.get('pods') or [], success=st.get('taskSucceed',0), failed=st.get('taskFailed',0),
                phase=st.get('phase'), deleting=bool(m.get('deletionTimestamp')), finalizers=m.get('finalizers',[]))
        if obj['kind'] == 'Pod' and 'probe' in m.get('labels',{}):
            cs = (st.get('containerStatuses') or [{}])[0]
            rec = json.loads(ann.get('sandbox.opensandbox.io/restart-record','{}'))
            out['pods'][name] = dict(pool=m['labels']['probe'], uid=m['uid'], ready=cs.get('ready',False)
                                     and not m.get('deletionTimestamp'), cid=cs.get('containerID'),
                                     n=cs.get('restartCount',0), record=rec.get('id'))
    return out

def wait(stage, good, timeout=200):
    until = time.monotonic() + timeout
    while True:
        snapshot = observe()
        if good(snapshot):
            report(stage, **snapshot)
            return snapshot
        if time.monotonic() > until:
            report('timeout-'+stage, **snapshot)
            raise TimeoutError(stage)
        time.sleep(.55)

def warm(s):
    return not s['batch'] and all(s['pools'].get(name)==[size,0] and sum(
        p['pool']==name and p['ready'] for p in s['pods'].values())==size for name,(size,_,_) in cases.items())

def evidence(s, label):
    # Count task invocations on the diagnostic volume. /tmp/job-output is on the writable container layer.
    def one(pod):
        lines = kube('exec', pod, '--', 'sh', '-c',
            'if test -d /tmp/job-output; then echo output; else echo clean; fi; if test -f /observations/jobs; then cat /observations/jobs; fi').splitlines()
        assert lines and lines[0] in ('clean','output') and all(v in ('created','exists') for v in lines[1:])
        return pod, dict(output=lines[0]=='output', attempts=lines[1:])
    with ThreadPoolExecutor(4) as pool:
        report(label, markers=dict(pool.map(one, sorted(s['pods']))))

def run(i, idle):
    for pool,(_,replicas,policy) in cases.items():
        name = 'work-'+pool
        if i>2 or pool=='unique':
            name += '-'+str(i)
        command = ['sh','-c', 'if mkdir /tmp/job-output; then echo created >> /observations/jobs; sleep 2; else echo exists >> /observations/jobs; exit 9; fi']
        create('BatchSandbox', name, dict(poolRef=pool, replicas=replicas, taskResourcePolicyWhenCompleted=policy,
               taskTemplate=dict(spec=dict(process=dict(command=command,execMode='Local')))))
    def done(s):
        if len(s['batch'])!=len(cases):
            return False
        for name,(_,count,policy) in cases.items():
            b = s['batch'][name]
            if b['success']+b['failed']!=count or len(b['pods'])!=count:
                return False
            if policy=='Release' and len(b['returned'])!=count:
                return False
        return True
    tasks = wait('completed-'+str(i),done)
    kube('delete',sandboxes,'--all','--wait=false')
    new = wait('idle-'+str(i),warm,260)
    rows = {}
    for name,b in tasks['batch'].items():
        before = idle['pods']
        after = new['pods']
        changed = [pod for pod in b['pods'] if pod not in after or pod not in before or before[pod]['cid']!=after[pod]['cid']]
        rows[name] = dict(name=b['name'],uid=b['uid'],pods=b['pods'],success=b['success'],failed=b['failed'],
                          changed=changed,release_persisted=len(b['returned']))
    report('cycle',index=i,rows=rows)
    evidence(new, 'evidence-'+str(i))
    return new

def main():
    assert os.environ.get('GITHUB_ACTIONS')=='true' and kube('config','current-context').strip()=='kind-kind'
    for name,(size,_,_) in cases.items():
        app = dict(name='main', image='local/executor:probe', imagePullPolicy='IfNotPresent', command=['/usr/local/bin/task-executor'],
                   readinessProbe=dict(tcpSocket=dict(port=5758),periodSeconds=1),
                   volumeMounts=[dict(name='store',mountPath='/var/lib/sandbox'),dict(name='observations',mountPath='/observations')])
        if name=='retained-b':
            app['volumeMounts']=app['volumeMounts'][1:]
        template = dict(metadata=dict(labels=dict(probe=name)),
                 spec=dict(automountServiceAccountToken=False,containers=[app],terminationGracePeriodSeconds=4,
                      volumes=[dict(name='store',emptyDir={}),dict(name='observations',emptyDir={})]))
        spec = dict(template=template,capacitySpec=dict(poolMin=size,poolMax=size,bufferMin=1,bufferMax=size),
                    recycleStrategy=dict(type='Restart' if name!='delete' else 'Delete'))
        create('Pool',name,spec)
    idle = wait('warm',warm)
    for i in range(1,5):
        idle = run(i,idle)
        if i==2:
            kube('delete','pod','pool-manager','--wait=true','--timeout=30s')
            kube('run','pool-manager','--image=local/executor:probe','--restart=Never','--image-pull-policy=Never',
                 '--env=POD_NAMESPACE=default','--overrides={"spec":{"serviceAccountName":"pool-controller"}}',
                 '--command','--','/usr/local/bin/manager','--health-probe-bind-address=:18333')
            kube('wait','pod/pool-manager','--for=condition=Ready','--timeout=75s')
            time.sleep(36)
            idle = wait('after-restart',warm)
            evidence(idle,'recovered')
    kube('delete',pools,'--all','--wait=false')
    wait('clean',lambda s:not any(s.values()))
    kube('delete','pod','pool-manager','--wait=true','--timeout=30s')

if __name__=='__main__':
    main()
