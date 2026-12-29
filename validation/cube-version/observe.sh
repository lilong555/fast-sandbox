#!/usr/bin/env bash
set -eu
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
df -h / /data/cubelet
sudo systemctl show -p ActiveState -p NRestarts cube-sandbox-cubelet.service cube-sandbox-cubemaster.service || true
sudo python3 - <<'PY'
import os,re,subprocess
from collections import Counter
def emit(label,lines):
    summary=Counter()
    for line in lines:
        if "collect envd version:" not in line:
            continue
        tag=re.search(r"collect envd version: (\d+\.\d+\.\d+|no semver in output|non-zero exit|timed out|start failed|exec failed|.*?failed:|recovered from panic)",line)
        value=tag[1] if tag else "other"
        if not re.fullmatch(r"[0-9a-z. -]{1,38}", value):
            value="other"
        summary[value]+=1
    if summary:
        print("VERSION_LOG",label,dict(summary))
logs=subprocess.run(["journalctl","--no-pager","-u","cube-sandbox-cubelet","-n","10000"],capture_output=True,text=True,errors="ignore")
emit("journal",logs.stdout.splitlines())
for root in ("/data/log","/var/log/cube-sandbox-one-click","/usr/local/services/Cubelet/log","/usr/local/services/Cubelet/logs"):
    for d,_,files in os.walk(root):
        for f in files:
            path=os.path.join(d,f)
            if 'cubelet' in path.lower() and f.endswith('.log') and os.path.isfile(path) and not os.path.islink(path):
                with open(path,errors="replace") as file:
                    emit(os.path.basename(f),file)
PY
if command -v cubecli >/dev/null; then sudo cubecli containerd-ctr containers list -q |wc -l;fi
