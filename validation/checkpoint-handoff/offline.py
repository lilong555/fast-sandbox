"""Cold restore on a compatible Kind node after the publishing worker stops."""
from pathlib import Path
import json, os, subprocess as sp, time
from handoff import (api, cr, reachable, command, emit, make_sandbox, remove, seed, verify, http,
    kube, wait_state, sessions, clock, ms, spawn_watch, wait_until, cached, checkpoint, nodes, fc_rss, old)

cluster='native-handoff'
worker=cluster+'-worker'
live=cluster+'-control-plane'
out=Path(os.environ['E'])

def inspect():
    data=json.loads(sp.check_output(['docker','inspect',worker],timeout=12))[0]
    assert data['Config']['Labels']['io.x-k8s.kind.cluster']==cluster
    assert data['Config']['Labels']['io.x-k8s.kind.role']=='worker'
    return data['State']['Running']

def ready():
    node=json.loads(kube('get','node',worker,'-o','json'))
    return next(c['status'] for c in node['status']['conditions'] if c['type']=='Ready')

def record(sid):
    obj=json.loads(kube('get','sandboxes.sandbox.fast.io',sid,'-o','json'))
    status=obj.get('status',{})
    return dict(**cr(sid),desired=obj['spec'].get('state'),
         conditions=[[v.get('type'),v.get('status'),v.get('reason')] for v in status.get('conditions',[])])

def place_pair():
    by_name=nodes()
    assert set(by_name.values())=={worker,live} and len(by_name)==2,by_name
    by_node={}
    for _ in range(2):
        sid,h=make_sandbox()
        by_node[by_name[cr(sid)['placement']]]=sid,h
    assert len(by_node)==2 and len(fc_rss())==2
    return by_node[worker],by_node[live]

def container_identity():
    pods=json.loads(kube('get','pods','-l','app=sandbox-fastlet','--field-selector','spec.nodeName='+worker,'-o','json'))['items']
    for pod in pods:
        if pod['metadata'].get('deletionTimestamp'):continue
        ctrs=pod.get('status',{}).get('containerStatuses',[])
        if len(ctrs)!=len(pod['spec']['containers']) or not all(c.get('ready') for c in ctrs):continue
        return next(c.get('containerID') for c in ctrs if c['name']=='fastlet')

def source_back(before):
    start=clock()
    if not inspect():
        sp.run(['docker','start',worker],check=True,timeout=60)
    wait_until(lambda: ready()=='True',140)
    emit('kube-ready',elapsed_ms=ms(start))
    def fresh():
        current=container_identity()
        if not current or before==current:return False
        return set(nodes().values())=={live,worker}
    wait_until(fresh,360)
    emit('fastlet-ready',elapsed_ms=ms(start),new_container=True)
    stable=clock()
    while ms(stable)<12000:
        if ms(start)>440000:raise TimeoutError("two live Fastlets after restart")
        if not fresh():stable=clock()
        time.sleep(1.0)
    emit('pool-stable',elapsed_ms=ms(start))

def run():
    (sid,h),(blocker,bh)=place_pair()
    token,probe=seed(h)
    first=verify(h,token,probe)
    base=cr(sid)
    t=clock()
    c,_=api('POST','/'+sid+'/pause')
    assert c==202,c
    wait_state(sid,'Paused')
    paused=cr(sid)
    emit('paused',ms=ms(t),status=paused)
    assert paused['state'] in ('Publishing','Paused') and not paused['placement']
    assert old(h)!=200
    def is_published():
        st=cr(sid)
        return st['state']=='Paused' and st['publish']=='Published'
    wait_until(is_published,260)
    published=ms(t)
    cp=checkpoint(sid)
    digest=cp['artifactDigest']
    assert cp['fastletName']==base['placement'] and cp['checkpointID']==paused['id']
    assert not cached(live,digest)
    assert command(bh,'printf held')==(200,'held')
    assert inspect() and ready()=='True'
    emit('published',ms=published,source=worker,source_cached=cached(worker,digest),target=live,
         target_cached=cached(live,digest),uid=base['uid'],digest=digest,checkpoint=paused['id'])
    before=container_identity()
    assert before
    lost=clock()
    sp.run(['docker','stop','--time','20',worker],timeout=65,check=True)
    assert not inspect()
    emit('down',ms=ms(lost),worker_running=inspect(),worker_ready=ready())
    wait_until(lambda: ready()!='True',130)
    assert not inspect() and command(bh,'printf held')==(200,'held')
    st=record(sid)
    assert st['uid']==base['uid'] and st['publish']=='Published'
    emit('not-ready',ms=ms(lost),condition=ready(),status=st)
    t=clock()
    full,resp=api('POST','/'+sid+'/resume')
    duration=ms(t)
    st=record(sid)
    emit('full',code=full,ms=duration,reason=str(resp.get('code',''))[:100],status=st)
    assert full in (429,409,503) and st['id']==paused['id'] and not st['placement'],st
    assert st['publish']=='Published' and not cached(live,digest)
    assert command(bh,'printf held')==(200,'held')
    remove(blocker)
    assert len(fc_rss())==0
    t=clock()
    for n in range(5):
        ack,res=api('POST','/'+sid+'/resume')
        elapsed=ms(t)
        st=cr(sid)
        emit('resume',attempt=n+1,code=ack,ms=elapsed,status=st)
        if ack==202 or st['placement']:
            break
        assert ack in (429,409,503) and st['id']==paused['id']
        time.sleep(.7)
    wait_state(sid,'Running',270)
    running=ms(t)
    fresh=reachable(sid)
    ping=ms(t)
    value=verify(fresh,token,probe,first)
    command_ms=ms(t)
    after=cr(sid)
    assert after['uid']==base['uid'] and after['route']>base['route'] and not after['id']
    assert nodes().get(after['placement'])==live and not inspect()
    assert fresh['x-execd-access-token']==h['x-execd-access-token']
    time.sleep(1)
    value2=verify(fresh,token,probe,value)
    assert value2>value
    duplicate,_=api('POST','/'+sid+'/resume')
    again=cr(sid)
    assert after==again and len(fc_rss())==1
    emit('offline-restore',uid=base['uid'],source_running=inspect(),source_condition=ready(),
         first_code=full,accepted_code=ack,attempts=n+1,running_ms=running,ping_ms=ping,command_ms=command_ms,
         duplicate=duplicate,source=worker,dest=live,route_before=base['route'],route_after=after['route'],
         status=after,cache_after=cached(live,digest),markers=True,token_ok=True,advance=value2-value)
    source_back(before)
    time.sleep(5)
    assert verify(fresh,token,probe,value2)>value2
    assert cr(sid)==after and len(fc_rss())==1
    emit('rejoin',source_ready=ready(),vms=len(fc_rss()),uid=cr(sid)['uid'],route=cr(sid)['route'])
    remove(sid)
    testpair=place_pair()
    for check,headers in testpair:
        assert command(headers,'printf reusable')==(200,'reusable')
    emit('reuse',active=len(fc_rss()),slots=len(testpair))

if __name__=='__main__':
    assert os.environ['GITHUB_ACTIONS']=='true' and os.environ['KIND_CLUSTER']==cluster
    assert inspect()
    proc,thread=spawn_watch()
    try:
        run()
    finally:
        if not inspect():
            sp.run(['docker','start',worker],timeout=55)
        for sid in list(sessions):
            try:
                remove(sid)
            except Exception as exc:
                emit('teardown-error',error=type(exc).__name__)
        proc.terminate()
        proc.wait(10)
        thread.join(3)
        emit('cleanup',remaining=len(sessions),vmm=len(fc_rss()))
        assert not sessions and not fc_rss() and not kube('get','sandboxes.sandbox.fast.io','-o','name').strip()
