"""Two cold restores of the same live process across distinct Kubernetes nodes."""
from rounds import api,cr,endpoint,reachable,command,emit,make_sandbox,remove,seed,verify,fc_rss,http,kube,wait_state,sessions,clock,ms,spawn_watch
import hashlib,json,os,shutil,subprocess as sp,time
def nodes():
 return {p['metadata']['name']:p['spec']['nodeName'] for p in json.loads(kube('get','pods','-l','app=sandbox-fastlet','-o','json'))['items'] if not p['metadata'].get('deletionTimestamp') and all(x.get('ready') for x in p['status'].get('containerStatuses',[]))}
def wait_until(f,timeout=140):
 end=clock()+timeout
 while clock()<end:
  value=f()
  if value:return value
  time.sleep(.3)
 raise TimeoutError(f.__name__)
def cached(node,digest):
 key=hashlib.sha256(('checkpoint:sha256:'+digest).encode()).hexdigest()
 rc=sp.run(['docker','exec',node,'test','-f','/var/lib/fast-sandbox/firecracker/images/'+key+'/manifest.json']).returncode
 assert rc in (0,1),rc
 return rc==0
def checkpoint(sid):
 item=json.loads(kube('get','sandboxes.sandbox.fast.io',sid,'-o','json'))
 return (((item.get('status') or {}).get('runtime') or {}).get('checkpoint') or {})
def old(h):
 try:return http(18081,'GET','/ping',headers=h,timeout=6)[0]
 except Exception as err:return type(err).__name__
def handoff(sid,h,token,probe,trial):
 tick=verify(h,token,probe)
 base=cr(sid)
 placement=nodes()
 assert len(placement)==2 and len(set(placement.values()))==2
 src=base['placement']
 dest=next(i for i in placement if i!=src)
 blocker,other=make_sandbox()
 assert cr(blocker)['placement']==dest
 t=clock()
 result,_=api('POST','/'+sid+'/pause')
 emit('pause-response',trial=trial,status=result,ms=ms(t))
 assert result==202
 wait_state(sid,'Paused')
 pause_ms=ms(t)
 paused=cr(sid)
 assert not paused['placement'] and paused['state'] in ('Publishing','Paused')
 stale=old(h)
 assert stale!=200,stale
 occupant,oh=make_sandbox()
 assert cr(occupant)['placement']==src
 assert command(other,'printf other')==(200,'other')
 assert command(oh,'printf reused')==(200,'reused')
 first=cr(sid)
 bad,res=api('POST','/'+sid+'/resume')
 under_capacity=cr(sid)
 emit('capacity',trial=trial,code=bad,observed_before=first,observed_after=under_capacity,occupant=src,peer=dest,ms=ms(t))
 assert bad in (409,429,503) and under_capacity['id']==paused['id'] and not under_capacity['placement']
 def published():
  st=cr(sid)
  if st.get('state')=='Paused' and st.get('publish')=='Published':return st
 durable=wait_until(published,240)
 publish_ms=ms(t)
 snap=checkpoint(sid)
 assert snap['checkpointID']==paused['id'] and snap['fastletName']==src
 digest=snap['artifactDigest']
 before=cached(placement[dest],digest)
 assert not before
 emit('published',trial=trial,elapsed=publish_ms,checkpoint_logical=snap.get('sizeBytes'),digest=digest,src=placement[src],dest=placement[dest],cached_at_dest=before,source_cache=cached(placement[src],digest))
 awaitable,_=api('POST','/'+sid+'/resume')
 emit('published-full',trial=trial,code=awaitable,after=cr(sid))
 assert awaitable in (409,429,503) and cr(sid)['id']==paused['id']
 remove(blocker)
 t_resume=clock()
 for tries in range(6):
  ack,resp=api('POST','/'+sid+'/resume')
  if ack==202:break
  emit('retry',code=ack,trial=trial)
  time.sleep(.7)
 assert ack==202,(ack,cr(sid))
 ack_ms=ms(t_resume)
 wait_state(sid,'Running',260)
 running=ms(t_resume)
 fresh=reachable(sid)
 status,_=http(18081,'GET','/ping',headers=fresh,timeout=10)
 assert status==200
 ping_ms=ms(t_resume)
 tick2=verify(fresh,token,probe,tick)
 first_command=ms(t_resume)
 time.sleep(1.5)
 tick3=verify(fresh,token,probe,tick2)
 assert tick3>tick2
 after=cr(sid)
 assert after['uid']==base['uid'] and after['route']>base['route'] and after['placement']==dest and not after['id']
 preserved_token=fresh['x-execd-access-token']==h['x-execd-access-token']
 assert command(oh,'printf still')==(200,'still')
 again,_=api('POST','/'+sid+'/resume')
 replay=cr(sid)
 assert replay['uid']==after['uid'] and replay['route']==after['route'] and replay['placement']==dest
 stale_after=old(h)
 emit('migration',trial=trial,preserved_token=preserved_token,sid=sid,uid=base['uid'],source=placement[src],destination=placement[dest],source_pod=src,destination_pod=dest,checkpoint=snap['checkpointID'],digest=digest,
      api_paused_ms=pause_ms,api_state=paused['state'],first_published_sample_ms=publish_ms,request_ms=ack_ms,running_ms=running,ping_ms=ping_ms,command_ms=first_command,
      first_full_code=bad,second_full_code=awaitable,duplicate_code=again,retries=tries,markers=True,counter_delta=tick3-tick2,previous_route=base['route'],route=after['route'],while_paused=stale,old_route_after_resume=stale_after,cache_after=cached(placement[dest],digest))
 assert preserved_token
 remove(occupant)
 return fresh
def main():
 assert os.environ.get('GITHUB_ACTIONS')=='true' and os.environ['KIND_CLUSTER']=='native-handoff'
 proc,thread=spawn_watch()
 try:
  sid,h=make_sandbox()
  token,probe=seed(h)
  for trial in (1,2):
   emit('space',trial=trial,free_home=shutil.disk_usage('/').free,free_xfs=shutil.disk_usage('/var/lib/fast-sandbox').free)
   h=handoff(sid,h,token,probe,trial)
 finally:
  for name in list(sessions):
   try:remove(name)
   except Exception as err:emit('delete-error',error=type(err).__name__)
  proc.terminate();proc.wait(10);thread.join(5)
  emit('cleanup',remaining=len(sessions),vmm=len(fc_rss()))
  assert not sessions and not fc_rss() and not kube('get','sandboxes.sandbox.fast.io','-o','name').strip()
if __name__=='__main__':main()
