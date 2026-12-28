from rounds import api, endpoint, reachable, command, http, kube, emit, cr, fc_rss, template, evidence, sessions, remove, wait_state, ns
from pathlib import Path
import os,json,subprocess as sp,time,sys,uuid
clock=time.monotonic
def sample(sid,trial,t,stage):
 data=json.loads(kube('get','sandboxes.sandbox.fast.io',sid,'-o','json','--ignore-not-found') or '{}')
 status=data.get('status') or {}
 runtime=status.get('runtime') or {}
 chk=runtime.get('checkpoint') or {}
 code,obj=api('GET','/'+sid)
 statusobj=obj.get('status') or {}
 pod=json.loads(kube('get','pods','-l','app=sandbox-fastlet','-o','json'))['items'][0]
 container=next(i for i in pod['status']['containerStatuses'] if i['name']=='fastlet')
 return emit('sample',stage=stage,trial=trial,elapsed=round(clock()-t,2),sid=sid,uid=data.get('metadata',{}).get('uid'),desired=data.get('spec',{}).get('state'),
     runtime=runtime.get('state'),checkpoint=chk.get('publishState'),route=status.get('dataPlane',{}).get('routeGeneration'),
     reasons=[(c.get('type'),c.get('status'),c.get('reason')) for c in status.get('conditions',[])],
     phase=statusobj.get('state'),http=code,fastlet_ready=container.get('ready'),restarts=container.get('restartCount'),
     fastlet_exit=(container.get('lastState',{}).get('terminated') or {}).get('reason'),vmm=len(fc_rss()))
def start(policy):
 spec=dict(templateId=template,timeout=1800,extensions={'bootstrap.execd.runtime-init':'enable'},metadata={'origin':'pause-recovery'})
 if policy:spec['networkPolicy']=dict(defaultAction='deny',egress=[dict(action='allow',target='example.com'),dict(action='allow',target='*.opensandbox.ai')])
 code,obj=api('POST','',spec)
 if code not in (200,201,202) or not obj.get('id'):
  raise RuntimeError((code,list(obj),str(obj.get('code',''))[:65]))
 sid=obj['id'];sessions.add(sid)
 wait_state(sid,'Running',80)
 h=reachable(sid)
 if not hasattr(start,'sizes'):
  code,data=command(h,'for d in /sys/class/block/vd*/size; do test -f "$d" && echo "$d $(cat "$d")"; done; df -k / |tail -1')
  emit('guest-disk',code=code,sectors=data)
  start.sizes=True
 return sid,h
def readstate(sid):
 try:
  h=reachable(sid,timeout=50)
  code,text=command(h,'''d=no; r=no; p=no; b=no
test "$(cat /var/tmp/round-disk 2>/dev/null)" = "$OPENSANDBOX_ID" && d=yes
test "$(cat /dev/shm/round-ram 2>/dev/null)" = "$OPENSANDBOX_ID" && r=yes
cmp /var/tmp/round-boot /proc/sys/kernel/random/boot_id >/dev/null 2>&1 && b=yes
test -s /var/tmp/round-pid && kill -0 "$(cat /var/tmp/round-pid)" 2>/dev/null && p=yes
printf '%s %s %s %s' "$d" "$r" "$b" "$p"''')
  if code==200 and len(text.split())==4:return dict(zip(('disk','ram','boot','process'),[v=='yes' for v in text.split()]))
  return {'code':code}
 except Exception as err:return {'error':type(err).__name__}
def trial(n,policy,long):
 sid,h=start(policy)
 assert command(h,'set -eu; test -n "$OPENSANDBOX_ID"; echo "$OPENSANDBOX_ID" >/var/tmp/round-disk; echo "$OPENSANDBOX_ID" >/dev/shm/round-ram; cat /proc/sys/kernel/random/boot_id >/var/tmp/round-boot; echo seeded')==(200,'seeded')
 assert command(h,'echo $$ >/var/tmp/round-pid; exec sleep 1400',True)[0]==200
 time.sleep(4)
 before=readstate(sid)
 assert before==dict(disk=True,ram=True,boot=True,process=True),before
 old=sample(sid,n,clock(),'before')
 assert old['vmm']==1 and old['fastlet_ready']
 with (evidence/f'pause-{n}.jsonl').open('w') as out:
  probe=sp.Popen(['sudo','env','-i','PATH='+os.environ['PATH'],'GITHUB_ACTIONS=true',sys.executable,'observe.py'],stdout=out)
  time.sleep(.3)
  t=clock()
  code,obj=api('POST','/'+sid+'/pause')
  emit('pause-response',trial=n,policy=policy,code=code,elapsed=round(clock()-t,2))
  first=sample(sid,n,t,'response')
  if code==202:
   for delay in (1,3,7,15,25,45,65,100):
    time.sleep(max(0,t+delay-clock()))
    first=sample(sid,n,t,'settling')
    if first['phase']=='Paused' or first['restarts']!=old['restarts']:break
  if first['phase']=='Paused':
   code,_=api('POST','/'+sid+'/resume')
   emit('resume-response',trial=n,code=code)
   if code==202:wait_state(sid,'Running',100)
  else:
   endtimes=(8,18,35,65,120,210,270,295,303,313,330,365) if long else (8,18,35)
   for after in endtimes:
    time.sleep(max(0,t+after-clock()))
    cur=sample(sid,n,t,'waiting')
    if after>=35 and cur['desired']=='Running' and cur['phase'] in ('Failed','Running') and cur['fastlet_ready']:break
  probe.wait(25)
 final=sample(sid,n,t,'after')
 state=readstate(sid) if final['phase']=='Running' else {'unavailable':True}
 restarted=final['restarts']!=old['restarts']
 emit('outcome',trial=n,policy=policy,sid=sid,restarted=restarted,http=final['http'],state=final['phase'],desired=final['desired'],markers=state,elapsed=round(clock()-t,3))
 if not restarted and first['phase']=='Paused' and state!=before:
  emit('mismatch',trial=n,state=state,expected=before)
 await_delete=clock()
 remove(sid)
 assert not fc_rss(),fc_rss()
 emit('cleared',trial=n,delete_s=round(clock()-await_delete,2))
 return restarted

def main():
 assert os.environ.get('GITHUB_ACTIONS')=='true' and os.environ['KIND_CLUSTER']=='native-latency'
 try:
  matrix=((True,True),(False,True),(False,False),(True,False),(False,True),(True,True),(True,False),(False,False))
  for i,(direct,policy) in enumerate(matrix+matrix[::-1]+matrix,1):
   fs=os.statvfs('/var/lib/fast-sandbox')
   assert fs.f_bavail*fs.f_frsize>12*2**30
   sp.run(['bash','mode.sh','on' if direct else 'off'],check=True)
   emit('mode',trial=i,direct=direct,policy=policy)
   trial(i,policy,False)
   sp.run(['bash','prune.sh'],check=True)
  sid,h=start(False)
  assert command(h,'printf reused')==(200,'reused')
  emit('reuse',sid=sid)
  assert not any(json.loads(line)['event']=='mismatch' for line in (evidence/'events.jsonl').read_text().splitlines())
  remove(sid)
 finally:
  for key in list(sessions):remove(key)
  emit('cleanup',remaining=len(sessions),vmm=len(fc_rss()))
  assert not fc_rss() and not kube('get','sandboxes.sandbox.fast.io','-o','name').strip()
if __name__=='__main__':main()
