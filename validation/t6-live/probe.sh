#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
test -s "$RUNNER_TEMP/cold-work/env"
source "$RUNNER_TEMP/cold-work/env"
unset GH_TOKEN GITHUB_TOKEN
export E2B_CONNECTION_RETRIES=0
cleanup(){
    local rc=$? down=0
    set +e
    trap - EXIT
    if [[ -s "$W/adapter.log" ]]; then
        "$W/venv/bin/python" run.py logs
    fi
    if [[ -s "$KUBECONFIG" ]]; then
        kubectl -n opensandbox-system exec daemonset/firecracker-runtime -c firecracker-agent -- sh -c 'cat /var/log/fast-sandbox/*' 2>/dev/null |
            sed -nE 's/.*firecracker agent pull completed.*elapsed="([0-9.ms]+)".*/PULL_DURATION \1/p'
        if [[ -f "$W/template-id" ]]; then
            "$W/venv/bin/python" run.py clean || rc=1
        fi
    fi
    if [[ -f "$START" && -d "$WORK" ]]; then
        timeout 160 bash "$START" down > "$W/down.log" 2>&1
        down=$?
        echo "TEARDOWN_RC $down"
    fi
    if [[ "$down" != "0" ]]; then exit 1; fi
    exit "$rc"
}
trap cleanup EXIT
test -c /dev/kvm
test -s "$KUBECONFIG"
kubectl version -o json | python3 -c 'import sys,json;print("KUBERNETES",json.load(sys.stdin)["serverVersion"]["gitVersion"])'
kubectl --namespace opensandbox-dataplane wait --for=condition=Ready pod -l app=sandbox-fastlet --timeout=45s
test -f "$W/built"
"$W/venv/bin/python" run.py probe
