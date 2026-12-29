#!/usr/bin/env bash
set -euo pipefail
test "$GITHUB_ACTIONS" = true
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_OS" = Linux
test -z "$(docker ps -aq --filter label=opensandbox.io/id)"
root=$PWD
cd "$root/checks/validation/workspace-contract"
export CASE_KEY
CASE_KEY="$(openssl rand -hex 24)"
echo "::add-mask::$CASE_KEY"
export IMAGE=ubuntu:24.04
export SANDBOX_CONFIG_PATH="$RUNNER_TEMP/service.toml"
control_log="$RUNNER_TEMP/local-control.log"
umask 077
for ref in opensandbox/execd:release-1.3.1 "$IMAGE"; do
    docker pull --quiet "$ref"
    case "$ref" in
        opensandbox/*) expected="opensandbox/execd@sha256:773e18fdef801f446f084bda3ed38271731e79549abf27e505a3e8cc8915cda8" ;;
        ubuntu:*) expected="ubuntu@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09" ;;
        *) exit 1 ;;
    esac
    test "$(docker image inspect --format '{{index .RepoDigests 0}}' "$ref")" = "$expected"
    docker image inspect --format 'PROVIDER {{index .RepoDigests 0}}' "$ref"
done
cat > "$SANDBOX_CONFIG_PATH" <<TOML
[server]
host = "127.0.0.1"
eip = "127.0.0.1"
port = 18731
api_key = "$CASE_KEY"
[log]
level = "INFO"
[runtime]
type = "docker"
execd_image = "opensandbox/execd:release-1.3.1"
execd_run_as_init = true
[docker]
network_mode = "bridge"
publish_host = "127.0.0.1"
TOML
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
export NO_PROXY=127.0.0.1,localhost
export no_proxy="$NO_PROXY"
"$root/provider/server/.venv/bin/opensandbox-server" >"$control_log" 2>&1 &
pid=$!
finish() {
    kill -TERM "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
    rm -f "$SANDBOX_CONFIG_PATH"
}
trap finish EXIT
for _ in {1..60}; do
    if curl --max-time 1 -fsS http://127.0.0.1:18731/health >/dev/null 2>&1; then break; fi
    kill -0 "$pid" 2>/dev/null || break
    sleep .5
done
if ! kill -0 "$pid" 2>/dev/null || ! curl -fsS http://127.0.0.1:18731/health; then
    grep -Eo '[[:alnum:]_]+Error:|[[:alnum:]_]+Exception:|File "[^"]+[.]py", line [0-9]+' "$control_log" | tail -15 || true
    exit 1
fi
echo
"$RUNNER_TEMP/paired/bin/python" -u run.py
test -z "$(docker ps -aq --filter label=opensandbox.io/id)"
echo "NO_SANDBOX_CONTAINERS"
