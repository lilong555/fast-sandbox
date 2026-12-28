"""Exercise the integration environment's eight-slot capacity and check neighboring guests."""
from concurrent.futures import ThreadPoolExecutor
import json,os,subprocess as sp,sys,time,shutil,threading
from rounds import (make_sandbox,seed,verify,remove,fc_rss,api,kube,emit,wait_state,
                    reachable,cr,evidence,sessions,ms,clock,command,spawn_watch)

def fastlet():
    p,=json.loads(kube('get','pods','-l','app=sandbox-fastlet','-o','json'))['items']
    st=next(c for c in p['status']['containerStatuses'] if c['name']=='fastlet')
    resources=next(c for c in p['spec']['containers'] if c['name']=='fastlet')['resources']
    return dict(uid=p['metadata']['uid'],ready=st['ready'],restarts=st['restartCount'],
         last=(st.get('lastState',{}).get('terminated') or {}).get('reason'),resources=resources)

def member():
    sid,h=make_sandbox()
    token,probe=seed(h)
    return sid,h,token,probe,verify(h,token,probe)

def op(items,verb):
    gate=threading.Barrier(len(items),timeout=20)
    def call(item):
        sid=item[0]
        gate.wait()
        t=clock()
        try:
            code,status=api('POST','/'+sid+'/'+verb)
            outcome=dict(code=code,reason=str(status.get('code',''))[:60])
        except Exception as err:
            outcome=dict(code=0,reason=type(err).__name__)
        return emit('response',verb=verb,sid=sid,ms=ms(t),**outcome)
    with ThreadPoolExecutor(max_workers=len(items)) as pool:
        return list(pool.map(call,items))

def probe_members(items):
    okay=[]
    for sid,h,token,probe,n in items:
        try:
            hdr=reachable(sid,timeout=6)
            now=verify(hdr,token,probe,n)
            ok=now>n and hdr['x-execd-access-token']==h['x-execd-access-token']
        except Exception as exc:
            emit('unavailable',sid=sid,status=cr(sid),error=type(exc).__name__)
            ok=False
        okay.append(ok)
    return okay

def free_all():
    for sid in list(sessions):
        remove(sid)
    assert not kube('get','sandboxes.sandbox.fast.io','-o','name').strip()
    assert not fc_rss()

def test_case(num,slots,count,direct):
    assert not sessions and not fc_rss()
    assert shutil.disk_usage('/var/lib/fast-sandbox').free > 14*2**30 and shutil.disk_usage('/').free > 17*2**30
    sp.run(['bash','mode.sh','on' if direct else 'off'],check=True)
    start=fastlet()
    emit('setup',trial=num,resident=slots,concurrent=count,direct=direct,fastlet=start)
    items=[member() for _ in range(slots)]
    time.sleep(5)
    assert len(fc_rss())==slots
    active,neighbors=items[:count],items[count:]
    with (evidence/f'pause-{num}.jsonl').open('w') as file:
        sampler=sp.Popen(['sudo','env','-i','PATH='+os.environ['PATH'],'GITHUB_ACTIONS=true',sys.executable,'sample-eight.py'],stdout=file)
        time.sleep(.35)
        t=clock()
        replies=op(active,'pause')
        codes=[r['code'] for r in replies]
        paused=[]
        for sid,*_ in active:
            try:
                if all(c==202 for c in codes):
                    wait_state(sid,'Paused',100)
                phase=api('GET','/'+sid)[1].get('status',{}).get('state')
                if phase=='Paused':paused.append(sid)
            except Exception as err:
                emit('state-error',sid=sid,error=type(err).__name__)
        elapsed=ms(t)
        assert sampler.wait(timeout=32)==0, "memory sampler failed"
    after=fastlet()
    emit('sample',trial=num,settled_ms=elapsed,codes=codes,ceased=len(paused),
         vms=len(fc_rss()),fastlet=after,states=[cr(v[0]) for v in items])
    prior=probe_members(neighbors)
    if len(paused)==count:
        # Keep the same VM state across a tool idle interval, then verify the first command.
        time.sleep(8)
        restored=op(active,'resume')
        for r in restored:
            if r['code']==202:
                try:wait_state(r['sid'],'Running',125)
                except Exception as err:emit('state-error',sid=r['sid'],error=type(err).__name__)
    else:
        time.sleep(35)
        restored=[]
    current=probe_members(items)
    report=emit('eight-result',trial=num,resident=slots,concurrent=count,direct=direct,codes=codes,
         pause_ms=[x['ms'] for x in replies],resume_codes=[x['code'] for x in restored],
         resume_ms=[x['ms'] for x in restored],after_s=round(ms(t)/1000,2),neighbors=prior,markers=current,
         fastlet_before=start,fastlet_after=fastlet(),remaining_vms=len(fc_rss()))
    free_all()
    sp.run(['bash','prune.sh'],check=True)
    return report

def main():
    assert os.environ.get('GITHUB_ACTIONS')=='true' and os.environ['KIND_CLUSTER']=='native-latency'
    proc,thread=spawn_watch()
    try:
        cases=[(1,1,False),(4,1,False),(8,1,False),(8,2,False),(8,4,False),
               (8,4,True),(8,2,True),(8,1,True),(4,1,True),(1,1,True)]
        for num,args in enumerate(cases,1):
            result=test_case(num,*args)
            if not all(result["markers"]):raise AssertionError("guest unavailable after pause or resume")
        sid,h=make_sandbox()
        assert command(h,'printf reuse')==(200,'reuse')
        emit('reuse',sid=sid)
    finally:
        free_all()
        proc.terminate()
        proc.wait(10)
        thread.join(2)
        emit('cleanup',remaining=len(sessions),vmm=len(fc_rss()))

if __name__=='__main__':main()
