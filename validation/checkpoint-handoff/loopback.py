"""Verify DART origin bytes against a loopback Range server, including isolated caches."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socket
import subprocess as sp
import tempfile
import threading
import time

MiB = 1 << 20
sizes = {'rootfs.ext4': 32*MiB, 'vmstate.snap': 15271, 'memory.snap': 8*MiB}
total = sum(sizes.values())
part = b'k' * (64 * 1024)


class Origin(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def do_GET(self):
        name = self.path.split('/')[-1]
        size = sizes[name]
        bounds = re.fullmatch(r'bytes=(\d+)-(\d*)', self.headers.get('Range', ''))
        if not bounds:
            self.send_error(400)
            return
        start, end = bounds.groups()
        start, end = int(start), min(int(end or size - 1), size - 1)
        length = end - start + 1
        if length > 1 and self.server.delay:
            time.sleep(self.server.delay)
        with self.server.lock:
            m = self.server.stats
            if length == 1:
                m['size_probe_bytes'] += 1
            else:
                m['payload'] += length
                m['ranges'] += 1
        self.send_response(206)
        self.send_header('Content-Length', str(length))
        self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        self.send_header('Accept-Ranges', 'bytes')
        self.end_headers()
        for i in range(0, length, len(part)):
            self.wfile.write(part[:min(length-i,len(part))])


def get(port, uri, n=None):
    conn = HTTPConnection('127.0.0.1', port, timeout=15)
    try:
        conn.request("GET", uri)
        res = conn.getresponse()
        if res.status != 200:
            raise RuntimeError((port, uri, res.status, res.read(200)))
        if n is None:
            return res.read().decode()
        length = 0
        while data := res.read(len(part)):
            assert data == part[:len(data)]
            length += len(data)
        assert length == n, (length, n)
    finally:
        conn.close()


def ports(n):
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(n)]
        for s in sockets:
            s.bind(('127.0.0.1',0))
        return [s.getsockname()[1] for s in sockets]


def shell_fn(script, name):
    return re.search(r'^'+name+r'\(\) \{.*?^\}', script, re.M | re.S)[0]


def check(source, folder, names):
    body = r'''
set -euo pipefail
NS=test TEMPLATE_ID=live RUSTFS_BUCKET=images
log() { echo "$*"; }
pass() { echo "$*"; }
die() { echo "$*" >&2; exit 1; }
fail() { die "$@"; }
osb_api() { echo '{"status":{"manifest_ref":"s3://images/live/manifest.json"}}'; }
rc() { cat "${3##*/}.size"; }
runtime_pods() { echo "$PODS"; }
kubectl() { cat "$4.metrics"; }
'''
    fn = "dart_byte_counters" if "dart_byte_counters()" in source else "dart_source_counters"
    for f in (fn,"p2p_evidence"):
        body += shell_fn(source, f) + "\n"
    proc = sp.run(['bash','-c',body+'p2p_evidence loopback'],cwd=folder,
                  capture_output=True, timeout=15,text=True,env=dict(os.environ,PODS=' '.join(names)))
    return [proc.returncode, (proc.stdout+proc.stderr).strip().splitlines()]


def stop(proc):
    proc.terminate()
    try:
        proc.wait(4)
    except sp.TimeoutExpired:
        proc.kill()
        proc.wait()


def scenario(args, mode, iteration, source, original):
    names = ['A'] if mode=='single' else ['A','B']
    with ExitStack() as stack:
        work = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='dart-counters-')))
        server = ThreadingHTTPServer(('127.0.0.1',0),Origin)
        server.lock = threading.Lock()
        server.stats = Counter()
        server.delay = args.delay_ms / 1000
        stack.callback(server.server_close)
        thread = threading.Thread(target=server.serve_forever,args=(.05,),daemon=True)
        thread.start()
        stack.callback(server.shutdown)
        for name,size in sizes.items():
            (work/(name+'.size')).write_text(json.dumps(dict(size_bytes=size)))
        c1,c2,p1,p2,a1,a2 = ports(6)
        peers = f'A@127.0.0.1:{p1},B@127.0.0.1:{p2}'
        ports_by_node = dict(A=(c1,p1,a1),B=(c2,p2,a2))
        for name in names:
            client, peer, admin = ports_by_node[name]
            args_dart = [str(args.dart.resolve()),'-prefix=dart',
                         f'-listen=127.0.0.1:{client}',f'-peer-listen=127.0.0.1:{peer}',
                         f'-admin=127.0.0.1:{admin}',f'-cache-dir={work/name}',
                         '-cache-size=128MiB','-mem-size=8MiB','-chunk-size=8MiB']
            if mode=='peers':
                args_dart += [f'-self-id={name}',f'-peers={peers}']
            log = stack.enter_context((work/(name+'.log')).open('w'))
            proc = sp.Popen(args_dart, stdout=log, stderr=sp.STDOUT,env=dict(os.environ,GOMAXPROCS='2'))
            stack.callback(stop,proc)
            for _ in range(60):
                if proc.poll() is not None:
                    raise RuntimeError((work/(name+'.log')).read_text())
                try:
                    get(admin,'/healthz')
                    break
                except OSError:
                    time.sleep(.05)
            else:
                raise RuntimeError("no health")
        for marker in ('cold','warm'):
            with ThreadPoolExecutor(max_workers=2) as pool:
                for file,n in sizes.items():
                    tasks = [pool.submit(get,ports_by_node[name][0],f'/dart/http://127.0.0.1:{server.server_port}/'+file,n) for name in names]
                    for t in tasks:
                        t.result()
            totals = Counter()
            for name in names:
                metrics=get(ports_by_node[name][2],'/metrics')
                (work/(name+'.metrics')).write_text(metrics)
                for key, val in re.findall(r'^dart_bytes_total\{direction="(origin_in|peer_in|client)"\} (\d+)$',metrics,re.M):
                    totals[key] += int(val)
                totals['origin_reads'] += int(re.search(r'^dart_block_source_total\{source="origin"\} (\d+)$',metrics,re.M)[1])
            before, after = check(original,work,names), check(source,work,names)
            result=dict(mode=mode,delay_ms=args.delay_ms,iteration=iteration,phase=marker,total=total,origin=dict(server.stats),counters=dict(totals),baseline=before,probe=after)
            print(json.dumps(result),flush=True)
            assert totals['origin_in'] == server.stats['payload']
            if mode=='peers':
                assert totals['origin_in'] >= total
            else:
                assert totals['origin_in'] == total * (2 if mode=='isolated' else 1)
            assert (after[0]!=0) == (mode=='isolated'), result
            if mode=='isolated':
                assert 'origin amplified:' in after[1][-1]
            if mode=='peers':
                assert totals['peer_in']>0


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dart',type=Path,required=True)
    parser.add_argument('--repo',type=Path,required=True,help='OpenSandbox worktree with the candidate diff on top of clean HEAD')
    parser.add_argument('--repeat',type=int,default=3)
    parser.add_argument('--delay-ms',type=int,default=0)
    parser.add_argument('--modes',nargs='+',choices=('single','peers','isolated'),default=['single','peers','isolated'])
    args=parser.parse_args()
    rel='scripts/fast-sandbox-env/integration-env.sh'
    source=(args.repo/rel).read_text()
    original=sp.check_output(['git','-C',str(args.repo),'show','HEAD:'+rel],text=True)
    for step in range(1,args.repeat+1):
        for mode in args.modes:
            scenario(args,mode,step,source,original)
