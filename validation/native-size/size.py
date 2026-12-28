"""Check the request, ext4 bytes, guest sectors, manifest and restore on native KVM."""
from pathlib import Path
import json,os,subprocess as sp, time,re
assert os.environ['GITHUB_ACTIONS']=='true'
root=Path(os.environ['RUNNER_TEMP'])
target=root/'measures'
for quantity in ('2Gi','2G','3Gi','30Gi'):
    spec={
       'image':'native-size:guest','kernel':'vmlinux.bin',
       'machine':{'vcpu':'1','memory':'512Mi'},'init':'/usr/local/sbin/sandbox-init',
       'entrypoint':['/bin/sh','-c','echo GUEST_VDA_SECTORS=$(cat /sys/class/block/vda/size) >/dev/console; exec tail -f /dev/null'],
       'readiness':{'warmupSeconds':4},'output':{'rootfsSize':quantity,'format':'native'}}
    dest=root/('output-'+quantity)
    dest.mkdir()
    mark=time.monotonic()
    cmd=['docker','run','--rm','--privileged','--network=none','--device','/dev/kvm:/dev/kvm','--device','/dev/net/tun:/dev/net/tun',
         '-v',str(root/'guest.tar')+':/input/guest.tar:ro','-v',str(dest)+':/build','-e','SANDBOX_TEMPLATE_SPEC='+json.dumps(spec),
         '-e','SANDBOX_TEMPLATE_WORKDIR=/build','-e','SANDBOX_TEMPLATE_IMAGE_TAR=/input/guest.tar','-e','SANDBOX_TEMPLATE_ALLOW_NO_PUBLISH=1',
         '-e','POD_NAME=e2e-pod','-e','POD_NAMESPACE=default','native-size:builder']
    cp=sp.run(cmd,stdout=sp.PIPE,stderr=sp.STDOUT,text=True,timeout=420)
    if cp.returncode:
        print(cp.stdout[-2500:]);raise RuntimeError((quantity,cp.returncode))
    duration=time.monotonic()-mark
    result=sp.check_output(['sudo','python3','-c',"""
import pathlib,sys,json,re,hashlib
d=pathlib.Path(sys.argv[1])
j=json.loads((d/'manifest.json').read_text())
boot=(d/'boot.console.log').read_text(errors='replace')
sectors=int(re.search('GUEST_VDA_SECTORS=([0-9]+)',boot)[1])
assert 'SANDBOX_READY' in boot
assert 'SANDBOX_HEARTBEAT' in (d/'restore.console.log').read_text(errors='replace')
assert sorted(j['files'])==['memory.snap','rootfs.ext4','vmstate.snap']
for name,v in j['files'].items():
    f=d/name
    assert f.stat().st_size==v['sizeBytes']
    with f.open('rb') as fd:assert hashlib.file_digest(fd,'sha256').hexdigest()==v['sha256']
st=(d/'rootfs.ext4').stat()
assert st.st_size==sectors*512==j['machine']['rootfsSizeMiB']*2**20
print(json.dumps(dict(declared_MiB=j['machine']['rootfsSizeMiB'],ext4_bytes=st.st_size,allocated_bytes=st.st_blocks*512,guest_sectors=sectors,logical_set_bytes=sum(x['sizeBytes'] for x in j['files'].values()),restored=True,booted=True,verified_files=len(j['files']),validation_field='validation' in j)))
""",str(dest)],text=True)
    row=json.loads(result)
    row.update(request=quantity,build_seconds=round(duration,2))
    print('NATIVE_SIZE',json.dumps(row),flush=True)
    (target/(quantity+'.json')).write_text(json.dumps(row,indent=2)+'\n')
    assert dest.parent==root and dest.name in {'output-2Gi','output-2G','output-3Gi','output-30Gi'}
    sp.run(['sudo','rm','-rf','--',str(dest)],check=True)
assert all(json.loads((target/(q+'.json')).read_text())['declared_MiB']==s*1024 for q,s in [('2Gi',3),('2G',2),('3Gi',4),('30Gi',33)])
