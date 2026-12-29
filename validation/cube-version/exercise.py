"""Build distinct XFS templates with the released CLI, then run clients in the guests."""
import collections
from contextlib import contextmanager
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import subprocess as sp
import time
import urllib.error
import urllib.request
import uuid

from e2b import Sandbox

assert os.environ["GITHUB_REPOSITORY"] == "lilong555/fast-sandbox"
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
assert os.environ["E2B_API_URL"] == "http://127.0.0.1:3000"
assert os.environ["E2B_SANDBOX_URL"] == "http://127.0.0.1:80"
assert importlib.metadata.version("e2b") == "2.29.5"
total = int(os.environ["TRIALS"])
assert total in range(1, 31)
cli = ["sudo", os.environ["MASTER_CLI"], "-a", "127.0.0.1", "--timeout", "8m", "template"]
image = os.environ["GUEST_IMAGE"]
assert re.fullmatch(r"(docker.io/library/|public.ecr.aws/docker/library/|mirror.gcr.io/library/)debian(:bookworm-slim|@sha256:[0-9a-f]{64})",image)
folder = Path(os.environ["RUNNER_TEMP"]) / "record"
folder.mkdir(exist_ok=True)
binary = bytes(range(256)) * 24
templates = set()
instances = set()
results = []


def emit(kind, **data):
    rec = {"event":kind,**data}
    print("LIFECYCLE", json.dumps(rec,sort_keys=True),flush=True)
    with (folder / "report.jsonl").open("a") as dest:
        dest.write(json.dumps(rec,sort_keys=True) + "\n")


def short(s):
    safe = [row for row in s.splitlines() if not re.search("password|credential|authorization|token|api.key|private|bearer|access.key|secret|[A-Za-z0-9]{80}",row,re.I)]
    return " ".join(safe[-3:])[:480]


def command(*args,limit=540):
    p = sp.run(cli+list(args),capture_output=True,text=True,timeout=limit)
    if p.returncode:
        raise RuntimeError(" ".join([args[0], short(p.stderr),short(p.stdout)]))
    try:
        return json.loads(p.stdout)
    except ValueError as e:
        raise RuntimeError("Expected CLI JSON from "+args[0]+": "+short(p.stdout[:500])) from e


def removed(sid):
    for _ in range(75):
        try:
            with urllib.request.urlopen(os.environ["E2B_API_URL"]+"/sandboxes/"+sid,timeout=8) as r:
                assert r.status == 200
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return True
            raise
        time.sleep(0.4)
    return False


def read_environment():
    raw = sp.run(["sudo",os.environ["CUBE_CLI"],"containerd-ctr","containers","list","-q"],
                 capture_output=True,text=True,timeout=15,check=True).stdout
    return set(raw.splitlines())


def check_deleted(tid):
    for _ in range(25):
        if not any(v.startswith(tid) for v in read_environment()):
            return True
        time.sleep(0.4)
    return False


def delete_template(tid):
    for _ in range(6):
        rc = sp.run(cli+["delete","--template-id",tid,"--force"],timeout=100,text=True,capture_output=True)
        if rc.returncode==0:
            assert check_deleted(tid)
            templates.remove(tid)
            emit("template_deleted",template=tid)
            return
        time.sleep(3)
    raise RuntimeError("template deletion: "+short(rc.stderr))


def values(value):
    if isinstance(value,dict):
        for k,v in value.items():
            if k in {"cube.master.components.envd.version","envd_version","envdVersion"} and isinstance(v,str):
                if re.fullmatch(r"\d+\.\d+\.\d+",v):
                    yield v
            yield from values(v)
    elif isinstance(value,list):
        for v in value:
            yield from values(v)


@contextmanager
def build(i):
    now = time.monotonic()
    name = "version-observe-"+uuid.uuid4().hex[:16]
    for attempt in range(24):
        try:
            submitted = command("create-from-image","--image",image,"--alias",name,
                 "--writable-layer-size","1G","--cpu","1000","--memory","1024",
                 "--enable-inject-envd","--envd-path",str(Path(os.environ["RUNNER_TEMP"])/"guest/envd"),"--expose-port","49983","--cmd","/bin/sh","--cmd=-c",
                 "--arg","exec sleep infinity","--json")
            break
        except RuntimeError as ex:
            if "no healthy nodes available" not in str(ex) or attempt==23:
                raise
            time.sleep(4)
    job = submitted["job"]
    tid = job["template_id"]
    jid = job["job_id"]
    assert re.fullmatch("[a-zA-Z0-9_-]+",tid) and re.fullmatch("[a-zA-Z0-9_-]+",jid)
    templates.add(tid)
    emit("submitted",trial=i,template=tid,job=jid)
    try:
        watched = command("watch","--job-id",jid,"--json")
        job = watched["job"]
        if job["status"]!="READY":
            raise RuntimeError("template status "+str(job["status"])+": "+short(str(job.get("error_message",""))))
        assert check_deleted(tid)
        meta = command("info","--template-id",tid,"--include-request","--json")
        versions = sorted(set(values(meta)))
        emit("ready",trial=i,template=tid,seconds=round(time.monotonic()-now,3),metadata_versions=versions,temporary_removed=True)
        yield tid
    finally:
        delete_template(tid)


def guest(i,tid):
    sandbox=Sandbox.create(template=tid,timeout=100,request_timeout=45)
    sid=sandbox.sandbox_id
    instances.add(sid)
    emit("instance",trial=i,sandbox=sid,template=tid)
    try:
        reported=sandbox.get_info(request_timeout=10).envd_version
        srv=sandbox.commands.run("envd --version 2>&1",user="root",timeout=8,request_timeout=12)
        actual=re.search(r"\d+\.\d+\.\d+",srv.stdout)[0]
        assert actual == "0.5.7",actual
        state=sandbox.commands.run('id -un; if id -u user >/dev/null 2>&1; then echo user-present; else echo user-absent; fi',
                                  user="root",timeout=8,request_timeout=12)
        assert state.stdout.splitlines()==["root","user-absent"],state.stdout[:100]
        def test(user):
            try:
                result=sandbox.commands.run("id -un",user=user,timeout=8,request_timeout=12)
                who=result.stdout.strip()
                assert who=="root"
            except Exception as exc:
                who=type(exc).__name__
            try:
                path="/tmp/loopback-"+("explicit" if user else "default")
                sandbox.files.write(path,binary,user=user,request_timeout=12)
                content=sandbox.files.read(path,format="bytes",user=user,request_timeout=12)
                assert len(content)==6144 and bytes(content)==binary
                label=hashlib.sha256(content).hexdigest()
            except Exception as exc:
                label=type(exc).__name__
            return dict(command=who,file=label)
        implicit=test(None)
        root=test("root")
        control=dict(command="root",file=hashlib.sha256(binary).hexdigest())
        row=dict(trial=i,sandbox=sid,template=tid,reported=reported,actual=actual,implicit=implicit,explicit=root)
        emit("client",**row)
        assert control==root,(control,root)
        if actual==reported:
            assert implicit==root
        if reported!=actual and not any(r["reported"]!=r["actual"] for r in results):
            start=time.monotonic()
            for delay in (5,30):
                time.sleep(max(0,delay-(time.monotonic()-start)))
                current=sandbox.get_info(request_timeout=10).envd_version
                default=test(None)
                explicit=test("root")
                assert explicit==control
                emit("repeat",trial=i,template=tid,sandbox=sid,after_seconds=round(time.monotonic()-start,3),
                     reported=current,implicit=default,explicit=explicit)
        results.append(row)
        return row
    finally:
        sandbox.kill(request_timeout=20)
        assert removed(sid)
        instances.remove(sid)
        emit("sandbox_deleted",sandbox=sid,code=404)


emit("configuration",release=os.environ["CUBE_RELEASE"],sdk=importlib.metadata.version("e2b"),base_image=image,
     template_builds=total,guest_bytes=len(binary),payload=hashlib.sha256(binary).hexdigest())
before=read_environment()
try:
    for i in range(1,total+1):
        with build(i) as tid:
            row=guest(i,tid)
            if i==1 or row["reported"]!=row["actual"]:
                guest(i,tid)
        assert not instances and not templates
finally:
    for sid in list(instances):
        try:
            Sandbox.kill(sid,request_timeout=20)
            if removed(sid):
                instances.remove(sid)
        except Exception as error:
            emit("cleanup_exception",resource="sandbox",kind_name=type(error).__name__)
    for tid in list(templates):
        try:
            delete_template(tid)
        except Exception as error:
            emit("cleanup_exception",resource="template",kind_name=type(error).__name__)
    new=read_environment()-before
    emit("cleanup",instances=len(instances),templates=len(templates),additional_containers=len(new))
    assert not instances and not templates and not new
assert len({r['sandbox'] for r in results})==len(results)
emit("summary",templates=len({r["template"] for r in results}),instances=len(results),
     mismatching_templates=len({r["template"] for r in results if r["actual"]!=r["reported"]}),
     reports=dict(collections.Counter(r["reported"] for r in results)))
