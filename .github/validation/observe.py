"""Measure how long a new OnReplenish revision lacks pool-owned Ready evidence."""
import json
import os
import threading
import time
from pathlib import Path
from urllib.request import Request, urlopen

HOST = 'http://127.0.0.1:8099'
EXT = 'extensions.agents.x-k8s.io/v1beta1'
CORE = 'agents.x-k8s.io/v1beta1'
KINDS = {'sandboxclaims': 'SandboxClaim', 'sandboxwarmpools': 'SandboxWarmPool',
         'sandboxtemplates': 'SandboxTemplate'}
DELAYS = {'fast': '0s', 'slow': '5s', 'quiet': '5s', 'failed': '1h'}
COUNT = 16
INTERVAL = 2.5
TRACED = os.environ['CONTROLLER'] == 'traced'


def request(path, obj=None, method=None):
    headers = {'Content-Type': 'application/merge-patch+json' if method == 'PATCH' else 'application/json'}
    req = Request(HOST + path, data=json.dumps(obj).encode() if obj is not None else None,
                  method=method, headers=headers)
    with urlopen(req, timeout=20) as res:
        return json.load(res)


def wait_for(check, label, timeout=60):
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() > deadline:
            raise TimeoutError(label)
        time.sleep(0.2)


def template(revision, delay):
    container = {'name': 'runtime', 'image': 'local/ready-probe:1', 'imagePullPolicy': 'Never',
                 'env': [{'name': 'REVISION', 'value': revision}, {'name': 'STARTUP', 'value': delay}],
                 'readinessProbe': {'tcpSocket': {'port': 8080}, 'periodSeconds': 1}}
    return {'podTemplate': {'spec': {'terminationGracePeriodSeconds': 1, 'containers': [container]}}}


def watch(path, events, errors):
    rv = request(path)['metadata']['resourceVersion']

    def stream():
        try:
            with urlopen(HOST + path + '?watch=true&resourceVersion=' + rv, timeout=220) as response:
                for line in response:
                    now = time.time_ns()
                    item = json.loads(line)
                    obj = item['object']
                    if item['type'] == 'ERROR':
                        raise RuntimeError(obj)
                    meta = obj['metadata']
                    owner = next((o for o in meta.get('ownerReferences', []) if o.get('controller')), {})
                    status = obj.get('status', {})
                    cond = next((c for c in status.get('conditions', []) if c['type'] == 'Ready'), {})
                    event = {'time': now, 'rv': meta['resourceVersion'], 'uid': meta['uid'],
                             'name': meta['name'], 'generation': meta['generation'], 'kind': obj['kind'],
                             'owner': owner.get('uid'), 'ownerKind': owner.get('kind'),
                             'gone': bool(meta.get('deletionTimestamp')) or item['type'] == 'DELETED',
                             'ready': cond.get('status') == 'True', 'observed': cond.get('observedGeneration'),
                             'podIPs': bool(status.get('podIPs')), 'type': item['type']}
                    if obj['kind'] == 'Sandbox':
                        envs = obj['spec']['podTemplate']['spec']['containers'][0].get('env', [])
                        event['revision'] = next(e['value'] for e in envs if e['name'] == 'REVISION')
                    events.append(event)
        except Exception as err:
            errors.append(repr(err))

    threading.Thread(target=stream, daemon=True).start()


def current_ready(event):
    return event['ready'] and event['observed'] == event['generation'] and not event['gone']


def sample_log(namespace):
    rows = []
    for line in Path('/tmp/controller.log').read_text().splitlines():
        if not line.startswith('SAMPLE '):
            continue
        _, when, ns, pool, pool_uid, template_uid, generation, uid, member_gen, rv = line.split()
        if ns == namespace:
            rows.append({'time': int(when), 'pool': pool, 'owner': pool_uid, 'template': template_uid,
                         'templateGen': int(generation), 'uid': uid, 'generation': int(member_gen), 'rv': rv})
    return rows


def seconds(ns):
    return round(ns / 1e9, 3)


def trial(namespace):
    request('/api/v1/namespaces', {'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': namespace}})
    base = f'/apis/{EXT}/namespaces/{namespace}/'
    members = f'/apis/{CORE}/namespaces/{namespace}/sandboxes'
    errors, sandboxes, claims, pools, sources, issued = [], [], [], {}, {}, {}
    watch(members, sandboxes, errors)
    watch(base + 'sandboxclaims', claims, errors)

    def create(resource, name, spec):
        return request(base + resource, {'apiVersion': EXT, 'kind': KINDS[resource],
                                         'metadata': {'name': name}, 'spec': spec})['metadata']['uid']

    def change(pool, revision, delay):
        return request(base + 'sandboxtemplates/' + pool, {'spec': template(revision, delay)}, 'PATCH')['metadata']

    def ready_members(pool, revision):
        return [e for e in sandboxes if e['owner'] == pools[pool] and e['revision'] == revision and current_ready(e)]

    for pool in DELAYS:
        create('sandboxtemplates', pool, template('a', '0s'))
        pools[pool] = create('sandboxwarmpools', pool, {'replicas': 1, 'sandboxTemplateRef': {'name': pool},
                                                       'readinessGracePeriodSeconds': 30})
    wait_for(lambda: all(ready_members(pool, 'a') for pool in pools), 'initial ready members')
    for pool, delay in DELAYS.items():
        sources[pool] = change(pool, 'b', delay)
    time.sleep(4)
    assert all(e['revision'] == 'a' for e in sandboxes)
    assert all(item['metadata']['generation'] == 1 and item['status'].get('readyReplicas') == 1
               for item in request(base + 'sandboxwarmpools')['items'])
    start = time.time_ns()
    print(namespace, 'OnReplenish retained ready revision A in all four pools. Starting traffic.')
    for index in range(COUNT):
        time.sleep(max(0, (start - time.time_ns()) / 1e9 + index * INTERVAL))
        for pool in DELAYS:
            if pool == 'quiet' and index:
                continue
            name = f'{pool}-{index:02d}'
            sent = time.time_ns()
            uid = create('sandboxclaims', name, {'warmPoolRef': {'name': pool}})
            issued[uid] = {'pool': pool, 'index': index, 'sent': sent, 'name': name}
    stop = time.time_ns()
    print(namespace, 'traffic duration', seconds(stop - start), 'seconds')
    wait_for(lambda: all(ready_members(pool, 'b') for pool in ('fast', 'slow', 'quiet')), 'ready stock after traffic')
    healthy = {uid for uid, claim in issued.items() if claim['pool'] != 'failed' or claim['index'] == 0}
    wait_for(lambda: healthy <= {e['uid'] for e in claims if current_ready(e)}, 'healthy claims')
    wait_for(lambda: any(e['owner'] == pools['failed'] and e['gone'] and e['revision'] == 'b' for e in sandboxes),
             'automatic retirement of a failed idle member', 70)
    retired = {e['uid'] for e in sandboxes if e['owner'] == pools['failed'] and e['gone']}
    wait_for(lambda: any(e['owner'] == pools['failed'] and e['revision'] == 'b' and e['uid'] not in retired
                         and e['podIPs'] for e in sandboxes), 'automatic replacement')
    fix_time = time.time_ns()
    change('failed', 'c', '0s')
    wait_for(lambda: ready_members('failed', 'c'), 'corrected template ready after grace', 80)
    time.sleep(2)
    done = time.time_ns()
    samples = sample_log(namespace)
    assert not errors, errors
    evidence = {'pools': pools, 'templates': {p: [m['uid'], m['generation']] for p, m in sources.items()},
                'issued': issued, 'start': start, 'stop': stop, 'fix': fix_time, 'end': done,
                'sandboxes': sandboxes.copy(), 'claims': claims.copy(), 'samples': samples}
    Path(f'evidence/{namespace}.json').write_text(json.dumps(evidence, indent=2))
    final = {e['uid']: e for e in claims}
    assert set(final) == set(issued)
    assert {uid for uid, e in final.items() if current_ready(e)} == healthy
    for pool, owner in pools.items():
        source = sources[pool]
        cohort = {uid: claim for uid, claim in issued.items() if claim['pool'] == pool and claim['index'] > 0}
        transferred, pre_ready, cold, ready_after = [], [], [], []
        for uid, claim in cohort.items():
            adopted = next(e for e in sandboxes if e['owner'] == uid)
            assert adopted['revision'] == 'b'
            before = [e for e in sandboxes if e['uid'] == adopted['uid'] and e['owner'] == owner]
            if current_ready(final[uid]):
                assert any(e['uid'] == adopted['uid'] and e['owner'] == uid and current_ready(e) for e in sandboxes)
            if not before:
                assert adopted['type'] == 'ADDED'
                cold.append(uid)
                continue
            transferred.append(uid)
            if not any(current_ready(e) for e in before):
                pre_ready.append(uid)
                assert before[-1]['podIPs']
                if current_ready(final[uid]):
                    ready_after.append(uid)
        observed = ready_members(pool, 'b')
        seen = [s for s in samples if s['owner'] == owner and s['template'] == source['uid']
                and s['templateGen'] == source['generation']]
        known = {(e['uid'], e['rv'], e['generation']) for e in observed}
        assert all((s['uid'], s['rv'], s['generation']) in known for s in seen)
        if TRACED:
            assert any(s['owner'] == owner and s['templateGen'] == 1 for s in samples)
            assert bool(seen) == (pool != 'failed')
        during = {e['uid'] for e in claims if e['uid'] in cohort and current_ready(e) and e['time'] <= stop}
        result = {'trial': namespace, 'pool': pool, 'claimsB': len(cohort), 'adoptedB': len(transferred),
                  'preReadyAdoptions': len(pre_ready), 'preReadyThenClaimReady': len(ready_after),
                  'cold': len(cold), 'claimsReadyByStop': len(during),
                  'claimsReadyAtEnd': sum(current_ready(final[uid]) for uid in cohort),
                  'ownedReadyByStop': len({e['uid'] for e in observed if e['time'] <= stop}),
                  'firstOwnedReadyFromStart': seconds(observed[0]['time'] - start) if observed else None,
                  'firstSampleFromStart': seconds(seen[0]['time'] - start) if seen else None,
                  'traffic': seconds(stop - start)}
        if observed:
            result['firstReadyRelativeToStop'] = seconds(observed[0]['time'] - stop)
        if pool == 'failed':
            result['correctedToReady'] = seconds(ready_members(pool, 'c')[0]['time'] - fix_time)
            result['retiredBeforeEdit'] = len(retired)
            result['shortestFailedClaimAgeAtEnd'] = seconds(done - max(x['sent'] for x in cohort.values()))
        print('RESULT', json.dumps(result))
    request('/api/v1/namespaces/' + namespace, method='DELETE')
    wait_for(lambda: not request(members)['items'], 'namespace cleanup', 75)
    print(namespace, 'all Sandboxes removed')


for iteration in (1, 2):
    trial(f'run-{iteration}')
