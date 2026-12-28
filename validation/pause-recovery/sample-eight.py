"""Track a single Fastlet cgroup across a real pause request."""
import json,os,time
from pathlib import Path
assert os.environ.get('GITHUB_ACTIONS')=='true'
def vals(p):
 return {k:int(v) for k,v in (x.split() for x in p.read_text().splitlines())}
def sample():
 p=next(f for f in Path('/proc').glob('[0-9]*/comm') if f.exists() and f.read_text().strip()=='fastlet')
 c=Path('/sys/fs/cgroup')/(p.parent/'cgroup').read_text().strip().split(':',2)[2].lstrip('/')
 limit=int((c/'memory.max').read_text())
 if limit!=4352*2**20:raise AssertionError(limit)
 print(json.dumps(dict(event='start',ts_ns=time.time_ns(),limit=limit,pid=int(p.parent.name))),flush=True)
 end=time.monotonic()+18
 while time.monotonic()<end:
  stat=vals(c/'memory.stat')
  row={k:stat[k] for k in ('anon','file','kernel','file_mapped','file_dirty','file_writeback','shmem') if k in stat}
  row.update(event='sample',ts_ns=time.time_ns(),current=int((c/'memory.current').read_text()),events=vals(c/'memory.events'))
  if (c/'memory.peak').exists():row['peak']=int((c/'memory.peak').read_text())
  print(json.dumps(row),flush=True)
  if row['events']['oom_kill'] or not p.exists():break
  time.sleep(.01)
for _ in range(8):
 try:sample();break
 except (FileNotFoundError,StopIteration,ProcessLookupError):
  time.sleep(.05)
