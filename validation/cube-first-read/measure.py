"""Record only the first guest read and FIFO write result for the version probe."""
from pathlib import Path
import subprocess as sp
p = Path('CubeShim/shim/src/container/exec.rs')
assert sp.check_output(['git','hash-object',p], text=True).strip()=='5a1c2dfbb3a54817a37f1c886b8d60a96ddc4827'
s=p.read_text()
a=s.index('    pub async fn forward_stdout(')
b=s.index('    pub async fn forward_stderr(',a)
f=s[a:b]
i=f.index('        loop {')
f=f[:i]+'''        let mut measured = false;
        let mut first_read = |result: &str, n: usize| {
            if measured || !self.id.starts_with("cubesandbox-internal-probe-") {
                return;
            }
            measured = true;
            let sample = format!("FIRST_READ stage={} bytes={}\\n", result, n);
            if let Ok(mut out) = std::fs::OpenOptions::new()
                .append(true)
                .open("/data/log/Cubelet/version-first-read.txt")
            {
                let _ = std::io::Write::write_all(&mut out, sample.as_bytes());
            }
        };
'''+f[i:]
pos=f.index('                debugf!(')
f=f[:pos]+'''                if self.id.starts_with("cubesandbox-internal-probe-") && !measured {
                    let text = e.to_string().to_lowercase();
                    let category = if text.contains("invalid exec id") {
                        "invalid_exec"
                    } else if text.contains("eof") {
                        "eof"
                    } else if text.contains("input/output error") || text.contains("eio") {
                        "eio"
                    } else if text.contains("invalid argument") || text.contains("einval") {
                        "invalid_argument"
                    } else if text.contains("invalid container") {
                        "invalid_container"
                    } else {
                        "other_rpc_error"
                    };
                    first_read(category, 0);
                }
'''.replace(' && !measured','')+f[pos:]
old='''            if let Err(e) = file.write_all(&rsp).await {
'''
assert f.count(old)==1
f=f.replace(old,'''            let delivery = file.write_all(&rsp).await;
            first_read(if delivery.is_ok() { "written" } else { "fifo_error" }, rsp.len());
            if let Err(e) = delivery {
''')
p.write_text(s[:a]+f+s[b:])
