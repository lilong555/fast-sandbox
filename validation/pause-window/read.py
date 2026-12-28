from pathlib import Path
import json,os,re,sys
d=Path(os.environ["E"])
name=sys.argv[1]
log=(d/(name+".log")).read_text()
events=[s.split() for s in (d/(name+".events")).read_text().splitlines()]
def interval(a,b):
 start=next(i for i,v in enumerate(events) if v[0]==a)
 end=next(i for i,v in enumerate(events) if v[0]==b and i>start)
 return round((float(events[end][1])-float(events[start][1]))*1000,2)
out={"sample":name}
for key,action,wait,pattern in [
 ("pause","pause","sandbox_paused",r"pause->Paused \((?:checkpoint durable|resumable)\) (\d+)ms"),
 ("resume","resume","sandbox_running",r"resume->Running \(checkpoint restored\) (\d+)ms")]:
 actual=interval(action,wait)
 logged=int(re.search(pattern,log)[1])
 out[key]=dict(command_ms=actual,reported_ms=logged,extra_ms=round(logged-actual,2))
out["delete_ms"]=interval("kill","verify_sandbox_gone")
if name.startswith("inline"):
 summary=re.search(r"round-trip timings: pause->Paused (\d+)ms, resume->Running (\d+)ms",log)
 out["summary_diff_ms"]=int(summary[1])-out["pause"]["reported_ms"]
 assert int(summary[2])==out["resume"]["reported_ms"]
print("CLI_WINDOW "+json.dumps(out),flush=True)
if name.endswith("fixed"):
 assert abs(out["pause"]["extra_ms"])<250
 assert out.get("summary_diff_ms",0)==0
assert abs(out["resume"]["extra_ms"])<250
