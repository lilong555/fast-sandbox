"""Only for a disposable KVM host. Isolate the ordering of the internal probe."""
from pathlib import Path
import subprocess as sp
import runpy
runpy.run_path(str(Path(__file__).parent.parent/"cube-first-read/measure.py"))
root=Path('CubeShim/shim/src/container')
src=root/'exec.rs'
s=src.read_text()
for name in ('forward_std','forward_stdout'):
 start=s.index('    pub async fn '+name+'(')
 at=s.index('    ) {',start)
 s=s[:at]+'        '+('mut ' if name=='forward_stdout' else '')+'observed: Option<tokio::sync::oneshot::Sender<()>>,\n'+s[at:]
s=s.replace('.forward_stdout(state_out, client_out, log_out)', '.forward_stdout(state_out, client_out, log_out, observed)')
s=s.replace('            measured = true;','''            measured = true;
            if let Some(tx) = observed.take() {
                let _ = tx.send(());
            }''')
assert s.count('observed.take()')==1 and s.count('log_out, observed)')==1
src.write_text(s)
src=root/'mod.rs'
assert sp.check_output(['git','hash-object',src], text=True).strip()=='dc77bd6c3003f6cf1d4c6593f1ba62ab847ba124'
s=src.read_text()
pos=s.index('        let exec_passfd = self.exec_passfd_io_enabled(exec.tty.terminal);')
s=s[:pos]+'''        let order = if exec_id.starts_with("cubesandbox-internal-probe-") {
            std::fs::read_to_string("/data/log/Cubelet/read-order.txt").unwrap_or_default()
        } else {
            String::new()
        };
'''+s[pos:]
old=s.index('        state\n            .wait_process(client_wait, cid, real_id, exec_id, tx_containerd)',pos)
end=s.index('        Ok(())',old)
current=s[old:end].replace('std_client, self.log.clone())','std_client, self.log.clone(), None)')
assert current.count('self.log.clone(), None)')==1
other='''        if !exec_passfd && matches!(order.trim(), "dispatch" | "observe") {
            let conn = AsyncUtils::connect_agent(&self.sandbox_id).await;
            let mut signal = "connect_error";
            let now = std::time::Instant::now();
            if let Ok(conn) = conn {
                let std_client = agent_ttrpc::AgentServiceClient::new(conn);
                let (tx, rx) = tokio::sync::oneshot::channel();
                let observe = order.trim() == "observe";
                exec.forward_std(
                    exec.state.clone().unwrap(),
                    std_client,
                    self.log.clone(),
                    if observe { Some(tx) } else { None },
                ).await;
                signal = if observe {
                    match tokio::time::timeout(std::time::Duration::from_millis(500), rx).await {
                        Ok(Ok(())) => "first_result",
                        Ok(Err(_)) => "sender_closed",
                        Err(_) => "timeout",
                    }
                } else {
                    "dispatched"
                };
            }
            let elapsed_us = now.elapsed().as_micros();
            state
                .wait_process(client_wait, cid, real_id, exec_id, tx_containerd)
                .await;
            if let Ok(mut out) = std::fs::OpenOptions::new()
                .append(true)
                .open("/data/log/Cubelet/read-order-log.txt")
            {
                let line = format!("READ_ORDER mode={} signal={} us={}\\n", order.trim(), signal, elapsed_us);
                let _ = std::io::Write::write_all(&mut out, line.as_bytes());
            }
            return Ok(());
        }

'''
src.write_text(s[:old]+other+current+s[end:])
