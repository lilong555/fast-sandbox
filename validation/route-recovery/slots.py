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

def reason_group(body):
    value=str(body).lower()
    for keyword in ("not ready or is draining", "heartbeat is missing or stale",
                    "resource admission telemetry", "connection refused", "no fastlet",
                    "not ready", "deadline exceeded", "insufficient", "timed out",
                    "affinityfastletnotready", "retry", "unavailable"):
        if keyword in value:
            return keyword
    return ""

def status_watch(stop, trial, start):
    previous=None
    while not stop.is_set():
        try:
            pod,=json.loads(kube('get','pods','-l','app=sandbox-fastlet','-o','json'))['items']
            statuses=pod['status']['containerStatuses']
            ready={c['name']:c['ready'] for c in statuses}
            restarts={c['name']:c['restartCount'] for c in statuses}
            bound=pod['metadata'].get('deletionTimestamp') is None
            if (ready,restarts,bound)!=previous:
                emit('readiness',trial=trial,elapsed_ms=ms(start),ready=ready,restarts=restarts,bound=bound)
                previous=ready,restarts,bound
        except Exception as err:
            emit('sampling-error',error=type(err).__name__)
        stop.wait(1)

def op(items,verb):
    gate=threading.Barrier(len(items),timeout=20)
    def call(item):
        sid=item[0]
        gate.wait()
        t=clock()
        try:
            code,status=api('POST','/'+sid+'/'+verb)
            outcome=dict(code=code,reason=str(status.get('code',''))[:60],category=reason_group(status))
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

def sibling(stop,trial,item,t0):
    sid,h,*_ = item
    from rounds import http
    while not stop.is_set():
        record=dict(trial=trial,from_pause_s=round(clock()-t0,3))
        try:
            record['cached_ping']=http(18081,'GET','/ping',headers=h,timeout=4)[0]
        except Exception as exc:
            record['cached_error']=type(exc).__name__
        try:
            code,res=api('GET',f'/{sid}/endpoints/44772')
            record['lookup']=code
            hdr={k.lower():v for k,v in (res.get('headers') or {}).items()}
            keys=['opensandbox-ingress-to','x-execd-access-token']
            if code==200 and all(k in hdr for k in keys):
                record['same']=all(hdr[k]==h[k] for k in keys)
                record['fresh_ping']=http(18081,'GET','/ping',headers={k:hdr[k] for k in keys},timeout=4)[0]
        except Exception as exc:
            record['lookup_error']=type(exc).__name__
        record['sample_s']=round(clock()-t0,3)
        emit('sibling-route',**record)
        stop.wait(2)

def cached_members(items,num,stage):
    def one(item):
        sid,h,token,probe,n=item
        try:
            return verify(h,token,probe,n)>n
        except Exception as exc:
            emit('cached-error',trial=num,stage=stage,sid=sid,error=type(exc).__name__)
            return False
    with ThreadPoolExecutor(max_workers=len(items)) as pool:
        results=list(pool.map(one,items))
    emit('cached-commands',trial=num,stage=stage,okay=results)


def test_case(num,slots,count,direct):
    assert not sessions and not fc_rss()
    assert shutil.disk_usage('/var/lib/fast-sandbox').free > 14*2**30 and shutil.disk_usage('/').free > 17*2**30
    sp.run(['bash','mode.sh','on' if direct else 'off'],check=True)
    start=fastlet()
    emit('setup',trial=num,resident=slots,concurrent=count,direct=direct,fastlet=start)
    items=[member() for _ in range(slots)]
    time.sleep([5,1,9,3,7][num-1])
    assert len(fc_rss())==slots
    active,neighbors=items[:count],items[count:]
    stop=threading.Event()
    watcher=threading.Thread(target=status_watch,args=(stop,num,clock()),daemon=True)
    watcher.start()
    with (evidence/f'pause-{num}.jsonl').open('w') as file:
        sampler=sp.Popen(['sudo','env','-i','PATH='+os.environ['PATH'],'GITHUB_ACTIONS=true',sys.executable,'sample-eight.py'],stdout=file)
        time.sleep(.35)
        t=clock()
        route_watch=threading.Thread(target=sibling,args=(stop,num,neighbors[0],t),daemon=True)
        route_watch.start()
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
        assert sampler.wait(timeout=40)==0, "memory sampler failed"
    after=fastlet()
    emit('sample',trial=num,settled_ms=elapsed,codes=codes,ceased=len(paused),
         vms=len(fc_rss()),fastlet=after,states=[cr(v[0]) for v in items])
    cached_members(neighbors,num,'paused')
    prior=probe_members(neighbors)
    started=clock()
    assert len(paused)==count, (num,codes,fastlet(),len(paused))
    time.sleep(8)
    pending=active[:]
    attempts=[]
    first={}
    accepted={}
    rt=clock()
    for seq,sec in enumerate([0,2,5,10,18,30,45,65,90,120,155],1):
        if not pending:break
        time.sleep(max(0,rt+sec-clock()))
        st=fastlet()
        replies_now=op(pending,'resume')
        mapped={x['sid']:x for x in replies_now}
        next_pending=[]
        for item in pending:
            sid=item[0]
            row=mapped[sid]
            code=row['code']
            first.setdefault(sid,code)
            status=cr(sid)
            if code==202 or status.get('placement') or status.get('state') in ('Ready','Resuming'):
                accepted[sid]=ms(rt)
                continue
            if code not in (409,429,503,504) or not status.get('id'):
                emit('resume-error',trial=num,attempt=seq,sid=sid,code=code,state=status)
                continue
            next_pending.append(item)
        attempt=dict(seq=seq,t=round(ms(rt)/1000,3),codes=[r['code'] for r in replies_now],reasons=[r.get('category') for r in replies_now],
                     ready=st['ready'],restarts=st['restarts'],remaining=len(next_pending))
        emit('resume-check',trial=num,**attempt)
        attempts.append(attempt)
        pending=next_pending
    for sid in accepted:
        try:wait_state(sid,'Running',155)
        except Exception as err:emit('state-error',sid=sid,error=type(err).__name__)
    cached_members(neighbors,num,'retried')
    current=probe_members(items)
    stop.set()
    watcher.join(5)
    route_watch.join(12)
    elapsed_resume=ms(rt)
    emit('retry-window',trial=num,accepted=len(accepted),first_codes=list(first.values()),attempts=attempts,
         last_accepted_ms=max(accepted.values()) if accepted else None,markers_at_ms=elapsed_resume)
    restored=replies_now
    sp.run(['bash','health.sh',str(num)],timeout=55,check=True)
    report=emit('eight-result',trial=num,resident=slots,concurrent=count,direct=direct,codes=codes,
         pause_ms=[x['ms'] for x in replies],resume_codes=list(first.values()),
         resume_ms=[x['ms'] for x in restored],after_s=round(ms(t)/1000,2),neighbors=prior,markers=current,
         fastlet_before=start,fastlet_after=fastlet(),remaining_vms=len(fc_rss()))
    free_all()
    sp.run(['bash','prune.sh'],check=True)
    return report

def main():
    assert os.environ.get('GITHUB_ACTIONS')=='true' and os.environ['KIND_CLUSTER']=='native-latency'
    proc,thread=spawn_watch()
    try:
        cases=[(8,4,False)]*5
        for num,args in enumerate(cases,1):
            result=test_case(num,*args)
            if not all(result["markers"]):
                start=clock()
                for delta in (0,10,30,60):
                    time.sleep(max(0,start+delta-clock()))
                    st=fastlet()
                    emit('empty-pool',trial=num,seconds=ms(start)/1000,fastlet=st,guests=len(fc_rss()))
                    if st["ready"]:break
                sp.run(["bash","health.sh","empty"],check=True)
                if not st["ready"]:
                    assert all(result["codes"][i]==202 for i in range(4)) and not any(result["markers"][:4])
                    emit('persistent-rejection',trial=num,variant=os.environ['VARIANT'])
                    assert os.environ["VARIANT"]=="base", "guest unavailable after pause or resume"
                    return
                raise AssertionError("guests not restored by last retry")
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
