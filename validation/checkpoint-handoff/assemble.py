"""Prepare a two-node native-only integration job in the disposable checkout."""

import os
from pathlib import Path

start = Path(os.environ["START"])
source = start.read_text()


def rep(old, new):
    global source
    assert source.count(old) == 1, old
    source = source.replace(old, new)


def section(first, last, new):
    global source
    i = source.index(first)
    source = source[:i] + new + source[source.index(last, i) :]


rep('SERVER_API_KEY="fast-sandbox-env"', 'SERVER_API_KEY="$NATIVE_API_KEY"')
for stage in ("node_agent_up", "mitm_echo_up"):
    source = "".join(
        line
        for line in source.splitlines(True)
        if not ('run_stage "' in line and line.rstrip().endswith(" " + stage))
    )
section(
    '\tFSB_SRC_DIR="$FSB_DIR"',
    '\tlog "building the OpenSandbox egress',
    r"""
    # Build the pinned native binaries together, sharing the Go compiler cache.
    (
      set -e
      cd "$FSB_DIR"
      cp "$SOURCE_ARCHIVE" guest.tar
      sed -i -e '/^FROM .* AS oci-tools$/d' -e '/^COPY --from=oci-tools /d' \
        build/Dockerfile.{firecracker-runtime,sandboxtemplate-builder}
      sed -i '/^FROM golang:.* AS builder-build/,/^FROM ubuntu:/ { /^FROM ubuntu:/!d; }' build/Dockerfile.sandboxtemplate-builder
      sed -i 's@COPY --from=builder-build /out/@COPY .build/linux-amd64/@g' build/Dockerfile.sandboxtemplate-builder
      printf '\nCOPY guest.tar /opt/guest.tar\nENV SANDBOX_TEMPLATE_IMAGE_TAR=/opt/guest.tar\n' >>build/Dockerfile.sandboxtemplate-builder
      sed -i '1,/^FROM ubuntu:/ { /^FROM ubuntu:/!d; }' build/Dockerfile.fastlet
      sed -i 's@COPY --from=fastlet-build /out/@COPY .build/linux-amd64/@g' build/Dockerfile.fastlet
      mkdir -p .build/linux-amd64
      CGO_ENABLED=0 go build -trimpath -o .build/linux-amd64/ ./cmd/{controller,fastlet,fastlet-proxy,janitor,firecracker-runtime,sandbox-init,fsb-guest-control,sandboxtemplate-builder}
      for part in controller fastlet fastlet-proxy janitor firecracker-runtime sandboxtemplate-builder; do
        log "Building fsb-$part"
        docker build -q -f "build/Dockerfile.$part" -t "opensandbox/fsb-$part:dev" .
      done
    )
""",
)
section(
    '\tlog "building the OpenSandbox node-agent', "\n}", '\tpass "native images built"'
)
section(
    "\ntemplate_up() {",
    "\tlocal created",
    """
template_up() {
    kind load docker-image "$IMG_BUILDER" --name "$KIND_CLUSTER"
""",
)
lib = start.with_name("lib.sh")
lib.write_text(lib.read_text().replace('SERVER_API_KEY="fast-sandbox-env"', 'SERVER_API_KEY="$NATIVE_API_KEY"'))
for component in ('controller','server','gateway'):
    lines=source.splitlines(True)
    hits=[i for i,l in enumerate(lines) if '--set '+component+'.image.repository=' in l]
    assert len(hits)==1
    lines.insert(hits[0], '\t\t--set "'+component+'.nodeSelector.kubernetes\\.io/hostname=${KIND_CLUSTER}-control-plane" '+'\\'+'\n')
    source=''.join(lines)
start.write_text(source)

# Reserve additional room for each Fastlet process group.
manifest = start.parent / "manifests/pool/firecracker-egress-pool.yaml"
before = manifest.read_text()
line = '        image: "@FASTLET_IMAGE@"'
assert before.count(line) == 1
manifest.write_text(before.replace(line, line + """
        resources:
          requests:
            memory: 768Mi
          limits:
            memory: 4608Mi"""))
