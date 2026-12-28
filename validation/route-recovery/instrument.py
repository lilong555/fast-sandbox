"""Mark heartbeat and route transitions without changing their decisions."""
import os
import subprocess
from pathlib import Path
p=Path("internal/fastlet/sandbox/manager.go")
def insert(p, old, new):
    text=p.read_text()
    assert text.count(old)==1,(p,old)
    p.write_text(text.replace(old,new))
old="if suspendRoute {"
insert(p,old,old+'\n klog.InfoS("ROUTE_OBSERVE unverified","uid",sandboxID,"request_done",ctx.Err()!=nil)')
p=p.with_name("route_lifecycle.go")
insert(p,'"slices"','"slices"\n "runtime"')
insert(p,"m.routeReady = false",'''m.routeReady = false
    _, callerFile, callerLine, _ := runtime.Caller(1)
    klog.InfoS("ROUTE_OBSERVE revoked","file",callerFile,"line",callerLine)''')
insert(p,"m.routeReady = true",'''m.routeReady = true
    klog.InfoS("ROUTE_OBSERVE reconciled")''')
insert(p,"return publisher.SuspendRoute(ctx, publication)",'''requestDone := ctx.Err()!=nil
    err := publisher.SuspendRoute(ctx, publication)
    klog.InfoS("ROUTE_OBSERVE suspend","uid",publication.SandboxUID,"request_done",requestDone,"failed",err!=nil,"canceled",errors.Is(err, context.Canceled),"deadline",errors.Is(err,context.DeadlineExceeded))
    return err''')
p=Path("internal/fastlet/server/rpc_server.go")
s="sbStatuses := s.sandboxManager.GetSandboxStatuses(r.Context())"
insert(p,s,'''hbStart := time.Now()
    '''+s+'''
    klog.InfoS("ROUTE_OBSERVE heartbeat","ns",hbStart.UnixNano(),"duration_ms",time.Since(hbStart).Milliseconds(),"canceled",r.Context().Err()!=nil,"sandboxes",len(sbStatuses))''')
files=["internal/fastlet/sandbox/manager.go","internal/fastlet/sandbox/route_lifecycle.go",str(p)]
subprocess.run(["gofmt","-w",*files],check=True)
subprocess.run(["git","diff","--check"],check=True)
subprocess.run(["git","diff","--",*files],check=True)
