"""Read only aggregate cgroup counters and process sizes on the test runner."""
import json,os,sys,time
from pathlib import Path
if os.environ.get('GITHUB_ACTIONS')!='true':raise RuntimeError('isolated runner expected')
cg=Path('/sys/fs/cgroup')
duration=int(sys.argv[1])
def read(p):
    return p.read_text().strip()
def items(p):
    return {k:int(v) for k,v in (line.split() for line in read(p).splitlines())}
def sample(p):
    groups=[]
    for path in p.read_text().splitlines():
        cg_path=cg/path.split(':',2)[-1].lstrip('/')
        while (cg_path/'memory.max').is_file():
            limit=read(cg_path/'memory.max')
            if limit!='max':
                st=items(cg_path/'memory.stat')
                groups.append({**{k:st[k] for k in ('anon','file','kernel','shmem','file_dirty','file_writeback') if k in st},
                    'id':cg_path.name[-20:],'peak':int(read(cg_path/'memory.peak')) if (cg_path/'memory.peak').exists() else None,'max':int(limit),'current':int(read(cg_path/'memory.current')),'events':items(cg_path/'memory.events')})
            cg_path=cg_path.parent
    return groups
t=time.monotonic()
while time.monotonic()-t<duration:
    processes=[]
    for path in Path('/proc').glob('[0-9]*/comm'):
        try:
            cmd=read(path)
            if cmd not in ('fastlet','firecracker'):continue
            info=read(path.parent/'status')
            rss=int(next((s.split()[1] for s in info.splitlines() if s.startswith('VmRSS:')),0))
            processes.append(dict(comm=cmd,pid=int(path.parent.name),rss_kib=rss,mem=sample(path.parent/'cgroup')))
        except (FileNotFoundError,ProcessLookupError,PermissionError,ValueError):
            pass
    print(json.dumps(dict(ts_ns=time.time_ns(),processes=processes)),flush=True)
    time.sleep(.055 if any(p['comm']=='firecracker' for p in processes) else .25)
