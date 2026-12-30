"""Order lifecycle events in the one post-snapshot version probe per guest."""
from pathlib import Path
import subprocess as sp
p = Path('agent/src/rpc.rs')
assert sp.check_output(['git','hash-object',p],text=True).strip()=='6b6a4815678c373fa23e762e3b31dc3a94a9d92c'
s=p.read_text()
m='macro_rules! sl {'
assert s.count(m)==1
s=s.replace(m,'''mod version_events {
    use std::sync::atomic::{AtomicUsize, Ordering};

    static TICKET: AtomicUsize = AtomicUsize::new(1);
    static POS: [AtomicUsize; 8] = [const { AtomicUsize::new(0) }; 8];

    pub fn mark(idx: usize) -> bool {
        let ticket = TICKET.fetch_add(1, Ordering::SeqCst);
        POS[idx].compare_exchange(0, ticket, Ordering::SeqCst, Ordering::SeqCst).is_ok()
    }

    pub fn encode() -> String {
        POS.iter()
            .map(|val| val.load(Ordering::SeqCst).to_string())
            .collect::<Vec<_>>()
            .join(",")
    }
}

'''+m)
def add(start,end,changes):
 global s
 a=s.index(start)
 b=s.index(end,a)
 f=s[a:b]
 for src,out in changes:
  assert f.count(src)==1,src
  f=f.replace(src,out)
 s=s[:a]+f+s[b:]
add('    async fn do_wait_process(', '    async fn do_write_stream(', [
    ('let eid = req.exec_id;', '''let eid = req.exec_id;
        let internal = eid.starts_with("cubesandbox-internal-probe-");
        if internal { version_events::mark(0); }'''),
    ('p.exit_watchers.push(exit_send.clone());', '''if internal { version_events::mark(1); }
            p.exit_watchers.push(exit_send.clone());'''),
    ('p.cleanup_process_stream();', '''if internal { version_events::mark(2); }
                p.cleanup_process_stream();
                if internal { version_events::mark(3); }'''),
    ('ctr.processes.remove(&pid);', '''ctr.processes.remove(&pid);
        if internal { version_events::mark(4); }''')])
add('    async fn read_stdout(', '    async fn read_stderr(',[
    ('is_allowed!(req);','''if req.exec_id.starts_with("cubesandbox-internal-probe-") { version_events::mark(5); }
        is_allowed!(req);''')])
add('    async fn do_read_stream(', 'impl protocols::agent_ttrpc::AgentService for AgentService',[
    ('let eid = req.exec_id;','''let eid = req.exec_id;
        let trace_read = stdout && eid.starts_with("cubesandbox-internal-probe-");'''),
    ('let p = sandbox.find_container_process(cid.as_str(), eid.as_str())?;', '''let first = trace_read && version_events::mark(6);
            let p = match sandbox.find_container_process(cid.as_str(), eid.as_str()) {
                Ok(p) => p,
                Err(err) if first => {
                    version_events::mark(7);
                    return Err(anyhow!("{} probeorder{}endprobe", err, version_events::encode()));
                }
                Err(err) => return Err(err),
            };''')])
p.write_text(s)
