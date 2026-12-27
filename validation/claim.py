"""Observe real SandboxClaim adoption and an eight-second command after Ready."""
import os, time, subprocess, json, concurrent.futures

cases={f'{g}-{i}':g for i in range(1,4) for g in ['loop','backoff','once','healthy']}
start=time.monotonic()
def elapsed(): return round(time.monotonic()-start,3)
def say(*msg): print(elapsed(),*msg,flush=True)
def k(*args,obj=None):
    return subprocess.check_output(['kubectl',*args],input=json.dumps(obj) if obj else None,text=True,timeout=30)
def create(kind,name,spec):
    obj={'apiVersion':'extensions.agents.x-k8s.io/v1beta1','kind':kind,'metadata':{'name':name},'spec':spec}
    return json.loads(k('create','-f','-','-ojson',obj=obj))['metadata']['uid']
def owner(o):
    return next((ref['uid'] for ref in o['metadata'].get('ownerReferences',[]) if ref.get('controller')),None)
def ready(o):
    return next((v for v in o.get('status',{}).get('conditions',[]) if v['type']=='Ready'),{})
def get():
    objs=json.loads(k('get','pods,sandboxes,sandboxclaims','-ojson'))['items']
    return {kind:{o['metadata']['name']:o for o in objs if o['kind']==kind and not o['metadata'].get('deletionTimestamp')} for kind in ['Pod','Sandbox','SandboxClaim']}
def submit(n):return create('SandboxClaim','use-'+n,{'warmPoolRef':{'name':n}})
def probe(pod):
    t=elapsed()
    p = subprocess.run(['kubectl','exec',pod,'-c','app','--','sh','-c','echo started; sleep 8; echo completed'],text=True,capture_output=True,timeout=22)
    return dict(t=t,end=elapsed(),exit=p.returncode,stdout=p.stdout.strip().splitlines(),err=p.stderr[-130:].strip())
def workload(case):
    cmd={'healthy':'exec sleep 1200','once':'if test -e /run/check/once; then exec sleep 1200; fi; touch /run/check/once; sleep 3; exit 1'}.get(case,'sleep 5; exit 1')
    return {'podTemplate':{'spec':{'volumes':[{'name':'check','emptyDir':{}}],'containers':[{'name':'app','image':'busybox:1.37.0','imagePullPolicy':'IfNotPresent','command':['sh','-c',cmd],'volumeMounts':[{'name':'check','mountPath':'/run/check'}]}]}}}
def run(ex):
    ids={}
    for n,g in cases.items():
        create('SandboxTemplate',n,workload(g))
        ids[n]=create('SandboxWarmPool',n,{'sandboxTemplateRef':{'name':n},'replicas':1})
    obs={}; req={}; jobs={}; end_at=None
    begun=elapsed()
    while elapsed()-begun<148:
        if controller.poll() is not None: raise RuntimeError('controller exited')
        all=get()
        pods={owner(p):p for p in all['Pod'].values()}
        members={owner(sb):sb for sb in all['Sandbox'].values()}
        for n,g in cases.items():
            if n not in req:
                sb=members.get(ids[n])
                if not sb:continue
                pod=pods.get(sb['metadata']['uid'])
                if not pod:continue
                cs=pod.get('status',{}).get('containerStatuses',[{}])[0]
                restarts=cs.get('restartCount',0)
                r=ready(sb)
                is_ready=r.get('status')=='True'
                if not sb.get('status',{}).get('podIPs'):continue
                if g=='loop' and not (is_ready and restarts>=2 and cs.get('ready')):continue
                if g=='backoff' and not (not is_ready and restarts>=2 and not cs.get('ready') and 'running' not in cs.get('state',{})):continue
                if g=='once' and not (restarts==1 and is_ready and cs.get('ready')):continue
                if g=='healthy' and not (restarts==0 and is_ready and elapsed()-begun>=9):continue
                obs[n]=dict(request=elapsed(),uid=sb['metadata']['uid'],candidate=sb['metadata']['name'],pod=pod['metadata']['name'],pod_uid=pod['metadata']['uid'],ready=is_ready,ready_reason=r.get('reason'),message=r.get('message'),restarts=restarts,state=list(cs.get('state',{})),edges=[])
                req[n]=ex.submit(submit,n)
                say('request',n,obs[n])
            if not req[n].done():continue
            uid=req[n].result()
            c=all['SandboxClaim'].get('use-'+n)
            adopted=members.get(uid)
            if not c or not adopted:continue
            v=obs[n]
            v['same_sandbox']=adopted['metadata']['uid']==v['uid']
            p=pods.get(adopted['metadata']['uid'])
            if not p:continue
            v['same_pod']=p['metadata']['uid']==v['pod_uid']
            v.setdefault('bound',elapsed())
            r=ready(c).get('status')
            if not v['edges'] or v['edges'][-1][1]!=r:
                v['edges'].append([elapsed(),r])
                say('claim',n,v['edges'][-1])
            if r=='True' and n not in jobs:
                jobs[n]=ex.submit(probe,p['metadata']['name'])
        if len(jobs)==len(cases) and all_done(jobs):
            if end_at is None: end_at=elapsed()+6
            if elapsed()>end_at: break
        time.sleep(.25)
    for n,v in obs.items():
        if n in jobs:v['probe']=jobs[n].result()
        say('result',json.dumps({'name':n,**v},sort_keys=True))
    assert len(obs)==len(cases),set(cases)-set(obs)
    assert len(jobs)==len(cases),set(cases)-set(jobs)
    assert all_done(jobs)
    for n,v in obs.items():
        assert v['same_sandbox'] and v['same_pod'],n
        if cases[n]=='healthy':assert v['probe']['exit']==0 and 'completed' in v['probe']['stdout']
    k('delete','sandboxclaims','--all','--wait=false')
    k('delete','sandboxwarmpools','--all','--wait=false')
    k('delete','sandboxtemplates','--all','--wait=false')
    for _ in range(70):
        s=get()
        if not any(s.values()):
            say('cleanup: no Claims, Sandboxes or Pods')
            return
        time.sleep(1)
    raise RuntimeError('cleanup pending')
def all_done(jobs): return all(j.done() for j in jobs.values())

with open('/tmp/claim-manager.log','w') as log,concurrent.futures.ThreadPoolExecutor(12) as ex:
    controller=subprocess.Popen(['/tmp/manager','--extensions=true','--leader-elect=false'],stdout=log,stderr=subprocess.STDOUT)
    try:run(ex)
    finally:
        if controller.poll() is None:
            controller.terminate()
            controller.wait(timeout=20)
