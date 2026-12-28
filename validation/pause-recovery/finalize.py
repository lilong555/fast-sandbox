import json
import subprocess as sp
import time
import os
from rounds import api,kube,remove,sessions,ns,fc_rss,emit

if os.environ.get('GITHUB_ACTIONS')!='true' or os.environ['KIND_CLUSTER']!='native-latency':
    raise RuntimeError('expected an isolated test cluster')
observed=json.loads(kube("get","sandboxes.sandbox.fast.io","-o","json"))
for entry in observed['items']:
    name=entry["metadata"]["name"]
    assert name.startswith("fsb-")
    sessions.add(name)
    remove(name)
for _ in range(90):
    if not fc_rss():break
    time.sleep(1)
assert not fc_rss()
emit("cleanup-complete", remaining=len(sessions))
