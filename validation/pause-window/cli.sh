#!/usr/bin/env bash
set -euo pipefail
source "$RUNNER_TEMP/round/env"
kind_of_script="$1"; variant="$2"
marks="$E/$kind_of_script-$variant.events"
if [[ "$kind_of_script" == inline ]]; then
  source "$START"
  TEMPLATE_ID="$(cat "$WORK/template-id")"
else
  source "$OSB/scripts/fast-sandbox-env/verify/pause-resume.sh"
  resolve_osb
  require_template_id
fi
eval "$(declare -f osb_api | sed '1s/osb_api/command_under_test/')"
eval "$(declare -f wait_for | sed '1s/wait_for/wait_under_test/')"
osb_api() {
  case "$1 $2" in
    'sandbox create'|'sandbox pause'|'sandbox resume'|'sandbox kill') printf '%s %s\n' "$2" "$EPOCHREALTIME" >>"$marks" ;;
  esac
  if [[ "$1 $2" = "sandbox pause" ]]; then
    command_under_test "$@" 2>"$W/$kind_of_script-$variant.err"
  else
    command_under_test "$@"
  fi
}
wait_for() {
  wait_under_test "$@" || return $?
  case "$3" in
    sandbox_running|sandbox_paused|verify_sandbox_gone) printf '%s %s\n' "$3" "$EPOCHREALTIME" >>"$marks" ;;
  esac
  if [[ "$3" == sandbox_paused ]];then
     kubectl -n "$RESOURCE_NS" get sandbox "$VERIFY_ID" -o json |jq -c '{atCLI:.status.runtime.state,publish:.status.runtime.checkpoint.publishState,placement:.status.placement.fastletName}' >>"$E/$kind_of_script-$variant.cr" &
  fi
}
pause_resume_verify
test -z "$(kubectl -n "$RESOURCE_NS" get sandboxes.sandbox.fast.io --no-headers -o name)"
