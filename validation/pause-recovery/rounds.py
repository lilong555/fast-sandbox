"""Agent rounds on a disposable, single-Fastlet OpenSandbox native pool."""
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess as sp
import threading
import time

clock = time.monotonic
start = clock()
ns = 'opensandbox-dataplane'
work, evidence = map(lambda k: Path(os.environ[k]), ('WORK', 'E'))
api_key = os.environ['NATIVE_API_KEY']
template = (work / 'template-id').read_text().strip()
output_lock = threading.Lock()
events = []
sessions = set()
root = Path('/var/lib/fast-sandbox/control-plane/firecracker')

def ms(t):
    return round((clock() - t) * 1000, 1)

def emit(kind, **kv):
    row = dict(event=kind, at_ms=ms(start), ts_ns=time.time_ns(), **kv)
    text = json.dumps(row, sort_keys=True)
    with output_lock:
        with (evidence / 'events.jsonl').open('a') as f:
            print(text, file=f)
        print('ROUND', text, flush=True)
        events.append(row)
    return row

def http(port, method, path, obj=None, headers=None, timeout=90):
    conn = HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        h = dict(headers or {})
        if obj is not None:
            h['Content-Type'] = 'application/json'
        conn.request(method, path, None if obj is None else json.dumps(obj), h)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()

def api(method, resource, obj=None):
    status, raw = http(18080, method, '/v1/sandboxes'+resource, obj, {'OPEN-SANDBOX-API-KEY':api_key}, timeout=160)
    try:
        response = json.loads(raw) if raw else {}
    except (json.JSONDecodeError, UnicodeError):
        response = {}
    return status, response

def kube(*args):
    return sp.check_output(['kubectl','-n',ns,'--request-timeout=15s',*args],text=True,timeout=22)

def cr(sid):
    item = json.loads(kube('get','sandboxes.sandbox.fast.io',sid,'-o','json','--ignore-not-found') or '{}')
    if not item:
        return {}
    s = item.get('status') or {}
    rt = s.get('runtime') or {}
    ckpt = rt.get('checkpoint') or {}
    return dict(uid=item['metadata']['uid'],state=rt.get('state'),publish=ckpt.get('publishState'),
                id=ckpt.get('checkpointID'),placement=(s.get('placement') or {}).get('fastletName'),
                route=(s.get('dataPlane') or {}).get('routeGeneration'))

def watch(proc):
    for line in proc.stdout:
        fields=line.strip().split()
        if len(fields)!=10:
            continue
        event,sid,uid,rv,state,plane,publish,ckpt,assigned,route=fields
        emit('cr',op=event,sid=sid,uid=uid,rv=rv,state=state,plane=plane,publish=publish,
             checkpoint=ckpt,assignment=assigned,route=route)

def spawn_watch():
    tmpl='{{.type}} {{with .object}}{{.metadata.name}} {{.metadata.uid}} {{.metadata.resourceVersion}} {{or .status.runtime.state "-"}} {{or .status.dataPlane.state "-"}} {{or .status.runtime.checkpoint.publishState "-"}} {{or .status.runtime.checkpoint.checkpointID "-"}} {{or .status.placement.fastletName "-"}} {{or .status.dataPlane.routeGeneration 0}}{{end}}{{"\\n"}}'
    proc=sp.Popen(['kubectl','-n',ns,'get','sandboxes.sandbox.fast.io','--watch','--output-watch-events','-o','go-template='+tmpl],stdout=sp.PIPE,text=True)
    thread=threading.Thread(target=watch,args=(proc,),daemon=True)
    thread.start()
    return proc,thread

def wait_state(sid, target, seconds=180):
    t=clock()
    last=None
    while ms(t)<seconds*1000:
        code, obj=api('GET','/'+sid)
        phase=(obj.get('status') or {}).get('state')
        if (code,phase)!=last:
            emit('api-state',sid=sid,code=code,phase=phase)
            last=(code,phase)
        if code==200 and phase==target:
            return
        if phase=='Failed':
            raise RuntimeError(f'{sid} failed while waiting for {target}')
        time.sleep(0.1)
    raise TimeoutError(target)

def fc_rss():
    result=sp.run(['ps','--no-headers','-C','firecracker','-o','rss='],text=True,capture_output=True)
    return [int(r) for r in result.stdout.split()]

def endpoint(sid, timeout=15):
    t=clock()
    while ms(t)<timeout*1000:
        status,obj=api('GET',f'/{sid}/endpoints/44772')
        h={k.lower():v for k,v in (obj.get('headers') or {}).items()}
        if status==200 and h.get('opensandbox-ingress-to') and h.get('x-execd-access-token'):
            return {k:h[k] for k in ('opensandbox-ingress-to','x-execd-access-token')}
        time.sleep(.1)
    raise TimeoutError('gateway route')

def command(headers, script, background=False):
    obj = {'command':script,'background':background}
    if not background:
        obj['timeout']=15000
    status,raw=http(18081,'POST','/command',obj,headers,timeout=25)
    if status!=200:
        return status,None
    entries=[]
    for line in raw.splitlines():
        try:
            obj=json.loads(line.removeprefix(b'data:').strip())
        except (json.JSONDecodeError, UnicodeError):
            continue
        if isinstance(obj,dict):
            entries.append(obj)
    kinds=[e.get('type') for e in entries]
    if 'error' in kinds or 'execution_complete' not in kinds:
        raise RuntimeError('guest stream '+str(kinds[:6]))
    return status,''.join(e.get('text','') for e in entries if e.get('type')=='stdout').strip()

def reachable(sid,timeout=85):
    start=clock()
    failed=[]
    while clock()-start<timeout:
        try:
            h=endpoint(sid,timeout=2)
            code,data=http(18081,'GET','/ping',headers=h,timeout=6)
            if code==200:
                emit('reachable',sid=sid,took_ms=ms(start),retries=len(failed),codes=failed[:12])
                return h
            failed.append(code)
        except (OSError,TimeoutError) as e:
            failed.append(type(e).__name__)
        if len(failed) in (1,3,10,50,120):
            emit('route-wait',sid=sid,attempt=len(failed),code=failed[-1],elapsed_ms=ms(start),cr=cr(sid))
        time.sleep(.3)
    raise TimeoutError('gateway before user commands '+str(failed[:12]))

def make_sandbox():
    t=clock()
    code,obj=api('POST','',dict(templateId=template,timeout=2400,extensions={'bootstrap.execd.runtime-init':'enable'},metadata={'origin':'native-latency'}))
    if code not in (200,201,202) or not obj.get('id'):
        raise RuntimeError(f'create returned {code}, fields {list(obj)[:3]}, reason {str(obj.get("code"))[:80]}')
    sid=obj['id']
    sessions.add(sid)
    wait_state(sid,'Running')
    h=reachable(sid)
    status,sample=command(h,"printf warm")
    assert status==200 and sample=='warm'
    emit('ready',sid=sid,first_ms=ms(t),rss_kib=fc_rss(),cr=cr(sid))
    return sid,h

def remove(sid):
    t=clock()
    status,_=api('DELETE','/'+sid)
    assert status in (200,202,204,404),status
    while ms(t)<100000:
        if api('GET','/'+sid)[0]==404 and not cr(sid):
            sessions.remove(sid)
            emit('gone',sid=sid,elapsed_ms=ms(t))
            return
        time.sleep(.25)
    raise TimeoutError('delete')

def seed(h):
    token=secrets.token_hex(16)
    python="""import os,pathlib,time
p=pathlib.Path
nonce='"""+token+"""'
p('/var/tmp/round-disk').write_text(nonce)
p('/var/tmp/round-boot').write_text(p('/proc/sys/kernel/random/boot_id').read_text())
p('/var/tmp/round-pid').write_text(str(os.getpid()))
os.sync()
i=0
while True:
 i+=1
 p('/dev/shm/round-tmp').write_text(nonce+' '+str(i))
 os.replace('/dev/shm/round-tmp','/dev/shm/round-live')
 time.sleep(.15)
"""
    status,_=command(h,'exec python3 -c '+shlex.quote(python),True)
    assert status==200
    probe="""set -eu
test "$(cat /var/tmp/round-disk)" = """+token+"""
cmp /var/tmp/round-boot /proc/sys/kernel/random/boot_id
kill -0 "$(cat /var/tmp/round-pid)"
cat /dev/shm/round-live"""
    time.sleep(1)
    return token,probe

def verify(h, token, probe, last=-1):
    status,text=command(h,probe)
    assert status==200, status
    parts=text.split()
    assert len(parts)==2 and parts[0]==token, 'guest disk, boot ID, background process or RAM mismatch'
    assert int(parts[1])>=last
    return int(parts[1])

def roundtrip(sid,h,token,probe,trial,wait,neighbor):
    before=verify(h,token,probe)
    current=cr(sid)
    held=fc_rss()
    assert len(held)==1,held
    start_pause=clock()
    mark=ms(start)
    code,_=api('POST','/'+sid+'/pause')
    ack=ms(start_pause)
    assert code==202,code
    wait_state(sid,'Paused')
    paused=ms(start_pause)
    at_api=cr(sid)
    freed=fc_rss()
    emit('pause',sid=sid,trial=trial,accepted_ms=ack,api_paused_ms=paused,runtime=at_api,rss_kib=freed)
    assert at_api['state'] in ('Publishing','Paused') and not at_api['placement'] and not freed
    old_status,_=http(18081,'GET','/ping',headers=h,timeout=6)
    assert old_status!=200,old_status
    if neighbor:
        tt=clock()
        peer,peer_h=make_sandbox()
        assert current['placement']==cr(peer)['placement'] and current['placement']
        emit('slot-reused',sid=sid,trial=trial,peer=peer,since_pause_ms=ms(start_pause),neighbor_ms=ms(tt),source=cr(sid))
        remove(peer)
    if wait=='durable':
        until=clock()+180
        while clock()<until:
            snap=cr(sid)
            if snap.get('state')=='Paused' and snap.get('publish')=='Published':
                break
            time.sleep(.35)
        else:
            raise TimeoutError('durable')
    else:
        time.sleep(max(0,wait-ms(start_pause)/1000))
    pre_resume=cr(sid)
    assert pre_resume['uid']==current['uid']
    start_resume=clock()
    released_window=round((start_resume-start_pause)*1000-paused,1)
    status,_=api('POST','/'+sid+'/resume')
    resume_ack=ms(start_resume)
    assert status==202,status
    wait_state(sid,'Running',180)
    running=ms(start_resume)
    fresh=reachable(sid)
    route=ms(start_resume)
    ping_status,_=http(18081,'GET','/ping',headers=fresh,timeout=5)
    ping=ms(start_resume)
    assert ping_status==200,ping_status
    tick=verify(fresh,token,probe,before)
    first=ms(start_resume)
    time.sleep(.6)
    next_tick=verify(fresh,token,probe,tick)
    assert next_tick>tick
    after=cr(sid)
    assert current['uid']==after['uid'] and after['route']>current['route']
    assert h['opensandbox-ingress-to']!=fresh['opensandbox-ingress-to']
    assert h['x-execd-access-token']==fresh['x-execd-access-token']
    during=[x for x in events if x['event']=='cr' and x.get('sid')==sid and x['at_ms']>=mark and x['at_ms']<=mark+paused+released_window]
    def barrier(state):
        return next((round(x['at_ms']-mark,1) for x in during if x['state']==state and x['assignment']=='-'),None)
    emit('result',trial=trial,wait=wait,neighbor=neighbor,api_pause_ms=paused,cr_release_ms=barrier('Publishing'),cr_durable_ms=barrier('Paused'),
         durable_at_resume=pre_resume['state']=='Paused',cr_at_api=at_api['state'],release_window_ms=released_window,rss_before_kib=held[0],rss_after_kib=sum(freed),
         resume_ack_ms=resume_ack,running_ms=running,route_ms=route,ping_ms=ping,first_command_ms=first,
         uid=current['uid'],route_generation=after['route'],old_status=old_status,background_delta=next_tick-tick,markers=True)
    return fresh

def main():
    proc,thread=spawn_watch()
    try:
        sid,h=make_sandbox()
        token,probe=seed(h)
        for i,(delay,neighbor) in enumerate([('durable',False),(15,False),('durable',True),(30,False)],1):
            h=roundtrip(sid,h,token,probe,i,delay,neighbor)
        assert proc.poll() is None
        assert any(r.get('cr_durable_ms') for r in events if r['event']=='result')
    finally:
        for ident in list(sessions):
            remove(ident)
        proc.terminate()
        proc.wait(5)
        thread.join(3)
        assert not fc_rss()
        emit('cleanup',remaining=len(sessions),vmm=len(fc_rss()))

if __name__=='__main__':
    main()
