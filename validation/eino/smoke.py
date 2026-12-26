import json
import traceback
import os
import re
import subprocess
import time
import urllib.request
import urllib.error

def wait_deleted(sandbox):
    started = time.monotonic()
    request = urllib.request.Request(os.environ['CUBE_API_URL']+'/sandboxes/'+sandbox)
    while time.monotonic() - started < 40:
        try:
            with urllib.request.urlopen(request, timeout=5) as r:
                print(sandbox, json.load(r).get("state"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                print(sandbox, 'GET 404 after', round(time.monotonic()-started,3), 'seconds')
                return
            raise
        time.sleep(0.5)
    raise RuntimeError('sandbox still registered: '+sandbox)

def exercise(arg):
    run = subprocess.run(['./eino-cube']+([arg] if arg else []),timeout=95,capture_output=True,text=True)
    print('tool call',arg or 'normal',run.returncode,run.stdout,run.stderr[:900],flush=True)
    match = re.search(r'sandbox=([a-zA-Z0-9_-]+)',run.stderr)
    assert match, 'no sandbox created'
    wait_deleted(match.group(1))
    assert 'kill '+match.group(1) not in run.stderr
    if not arg:
        assert run.returncode == 0
        assert run.stdout.strip() == 'orders-1 {"coffee": 3, "tea": 7}'
    elif arg == '-fail':
        assert run.returncode != 0 and 'invalid' in run.stderr
    else:
        assert run.returncode != 0 and 'deadline exceeded' in run.stderr


failed = []
for arg in ['', '-fail', '-timeout=0s', '-timeout=1ms', '']:
    try:
        exercise(arg)
    except Exception:
        traceback.print_exc()
        failed.append(arg)
assert not failed, failed
