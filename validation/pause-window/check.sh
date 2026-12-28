#!/usr/bin/env bash
set -eu -o pipefail
source "$RUNNER_TEMP/round/env"
test -f "$W/ready"
for secret in "$NATIVE_API_KEY" "$RUSTFS_AK" "$RUSTFS_SK";do echo "::add-mask::$secret";done
code=0
for mode in original fixed; do
  if [[ "$mode" == fixed ]];then
    git -C "$OSB" apply "$FIX"
    bash -n "$START"
    bash -n "$OSB/scripts/fast-sandbox-env/verify/pause-resume.sh"
  fi
  for shape in inline standalone; do
    sample="$shape-$mode"
    echo "Measuring $sample"
    out="$W/$sample.log"
    rc=0
    timeout 720 bash cli.sh "$shape" "$mode" > "$out" 2>&1 || rc=$?
    grep -E 'pause->Paused|resume->Running|create->Running|round-trip timings|runtime state matches|checkpoint artifact updated|pause/resume sandbox deleted' "$out" > "$E/$sample.log" || true
    cat "$E/$sample.log"
    if [[ $rc != 0 ]]; then
      grep -Eiv 'secret|authorization|credential|bearer|api.key|accesskey|password|token|\.headers' "$out" |tail -25|cut -c1-225
      exit "$rc"
    fi
    python3 read.py "$sample" || code=1
    df -h / /var/lib/fast-sandbox
  done
done
exit "$code"
