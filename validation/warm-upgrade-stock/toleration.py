"""Apply one toleration to Sandbox creates inside a disposable Kind cluster."""
import base64
import http.server
import ipaddress
import json
import os
from pathlib import Path
import ssl
import subprocess
import threading
from contextlib import contextmanager

def b64(data):
    return base64.b64encode(data).decode()

class Inject(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        size=int(self.headers.get('Content-Length','0'))
        route, _, query = self.path.partition("?")
        node = self.client_address[0] == self.server.node
        if not self.server.total:
            print("Admission URI",route,"query",query.startswith("timeout="),"node",node,"size",size,flush=True)
        if route!="/test" or size<=0 or size>4_000_000 or not node:
            self.send_error(400)
            return
        request=json.loads(self.rfile.read(size))['request']
        assert request['operation']=='CREATE' and request['namespace'].startswith('admission-')
        assert request['kind']['group']=='agents.x-k8s.io' and request['kind']['kind']=='Sandbox'
        spec=request['object']['spec']['podTemplate']['spec']
        values=spec.get('tolerations',[])
        patch=[dict(op='add',path='/spec/podTemplate/spec/tolerations',
                    value=values+[dict(key='admission.example.org/pool',operator="Exists")])]
        result=dict(apiVersion="admission.k8s.io/v1",kind="AdmissionReview",
                    response=dict(uid=request['uid'],allowed=True,patchType="JSONPatch",patch=b64(json.dumps(patch).encode())))
        data=json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        self.server.total+=1

    def log_message(self,*args):
        return

@contextmanager
def admission():
    assert os.getenv('GITHUB_ACTIONS')=='true' and os.getenv('GITHUB_REPOSITORY')=='lilong555/fast-sandbox'
    def run(*args,**kwargs):
        return subprocess.check_output(args,timeout=35,**kwargs).decode().strip()
    assert run('kubectl','config','current-context')=='kind-kind'
    peer=json.loads(run("docker","inspect","kind-control-plane"))[0]["NetworkSettings"]["Networks"]["kind"]
    ip=peer["Gateway"]
    assert ipaddress.IPv4Address(ip).is_private
    root=Path(os.environ["RUNNER_TEMP"])
    cert,key=root/'webhook-test.crt',root/'webhook-test.key'
    run("openssl","req","-nodes","-newkey","rsa:2048","-x509","-days","1","-keyout",str(key),"-out",str(cert),
        "-subj","/CN=test.example.org","-addext",f"subjectAltName=IP:{ip}","-addext","extendedKeyUsage=serverAuth",stderr=subprocess.DEVNULL)
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert,key)
    with http.server.ThreadingHTTPServer((ip,0),Inject) as server:
        server.socket=ctx.wrap_socket(server.socket,server_side=True)
        server.node=peer["IPAddress"]
        server.total=0
        nodeport=server.server_address[1]
        config=dict(apiVersion='admissionregistration.k8s.io/v1',kind="MutatingWebhookConfiguration",metadata=dict(name="test.example.org"),
            webhooks=[dict(name="warm.test.example.org",sideEffects="None",failurePolicy="Fail",admissionReviewVersions=["v1"],timeoutSeconds=5,
                namespaceSelector={"matchLabels":{"test.example.org/inject":"true"}},
                rules=[dict(apiGroups=["agents.x-k8s.io"],apiVersions=["v1beta1"],resources=["sandboxes"],operations=["CREATE"],scope="Namespaced")],
                clientConfig={"url":f"https://{ip}:{nodeport}/test","caBundle":b64(cert.read_bytes())})])
        worker=threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        try:
            run('kubectl','create','-f','-',input=json.dumps(config).encode())
            yield
        finally:
            run('kubectl','delete','mutatingwebhookconfiguration','test.example.org','--ignore-not-found')
            server.shutdown()
            worker.join(8)
            key.unlink(missing_ok=True)
            cert.unlink(missing_ok=True)
            print('Admission responses',server.total,flush=True)
