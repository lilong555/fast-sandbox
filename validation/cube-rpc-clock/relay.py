"""Keep only the integer ticket vector from a failed guest lookup."""
import runpy
from pathlib import Path
runpy.run_path(str(Path(__file__).parent.parent/'cube-first-read/measure.py'))
p=Path('CubeShim/shim/src/container/exec.rs')
s=p.read_text()
mark='                    first_read(category, 0);'
assert s.count(mark)==1
p.write_text(s.replace(mark,'''                    first_read(category, 0);
                    if let Some((_, suffix)) = text.split_once("probeorder") {
                        if let Some((ticket, _)) = suffix.split_once("endprobe") {
                            if ticket.len() < 96 && ticket.split(',').count() == 8 &&
                                    ticket.bytes().all(|b| b == b',' || b.is_ascii_digit()) {
                                if let Ok(mut out) = std::fs::OpenOptions::new()
                                    .append(true).open("/data/log/Cubelet/version-first-read.txt") {
                                    let line = format!("GUEST_SEQUENCE {}\\n", ticket);
                                    let _ = std::io::Write::write_all(&mut out, line.as_bytes());
                                }
                            }
                        }
                    }'''))
