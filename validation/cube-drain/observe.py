"""Measure two reads of the same terminal stream while retaining the first result."""
from pathlib import Path
import subprocess as sp

p = Path("Cubelet/services/cubebox/envd_version.go")
assert sp.check_output(["git", "hash-object", str(p)],text=True).strip()=="08dd2fa0c19eca4d7ed45c24089fbaaca42bd8c3"
s=p.read_text()
anchor = "version = envdSemverRe.FindString(stdout.String())"
assert s.count(anchor)==1
s=s.replace(anchor,r'''early := stdout.String()
	version = envdSemverRe.FindString(early)
	t0 := time.Now()
	_, observation := runProbeCall(execCtx, func() (struct{}, error) {
		process.IO().Wait()
		return struct{}{}, nil
	})
	dt := time.Since(t0)
	late := stdout.String()
	fmt.Printf("OBSERVE_VERSION early=%d expected=%t late=%d complete=%t drained=%t wait_us=%d\n",
		len(early), version=="0.5.7", len(late), envdSemverRe.FindString(late)=="0.5.7", observation==nil, dt.Microseconds())''')
p.write_text(s)
sp.run(["gofmt","-w",str(p)],check=True)
assert p.read_text().count("version = envdSemverRe.FindString(")==1
sp.run(["git","diff","--check"],check=True)
sp.run(["git","diff","--",str(p)],check=True)
