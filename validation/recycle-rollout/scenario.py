"""Run repeated local jobs through the real task executor in a disposable Kind cluster."""
import json
import subprocess
import time

start = time.monotonic()
build = 'helm'
pools = 'pools.sandbox.opensandbox.io'
sandboxes = 'batchsandboxes.sandbox.opensandbox.io'
cases = {}
def kube(*args, body=None):
    r = subprocess.run(['kubectl', '-n', 'default', '--request-timeout=20s', *args],
        text=True, input=json.dumps(body) if body else None, capture_output=True, timeout=55)
    if r.returncode:
        raise RuntimeError((args, r.stderr[:300]))
    return r.stdout

def report(stage, **fields):
    print('TASK', json.dumps(dict(stage=stage, build=build, s=round(time.monotonic()-start,3), **fields),
          sort_keys=True), flush=True)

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
