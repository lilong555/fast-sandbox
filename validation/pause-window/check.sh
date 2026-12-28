#!/usr/bin/env bash
set -eu -o pipefail
source "$RUNNER_TEMP/round/env"
test -f "$W/ready"
for secret in "$NATIVE_API_KEY" "$RUSTFS_AK" "$RUSTFS_SK";do echo "::add-mask::$secret";done
code=0
for shape in inline standalone; do
 for mode in fixed original; do
    if [[ "$mode" == fixed ]];then
      git -C "$OSB" apply "$FIX"
      bash -n "$START"
      bash -n "$OSB/scripts/fast-sandbox-env/verify/pause-resume.sh"
    fi
    sample="$shape-$mode"
    echo "Measuring $sample"
    out="$W/$sample.log"
    rc=0
    bash diagnostics.sh summary
    timeout 640 bash cli.sh "$shape" "$mode" > "$out" 2>&1 || rc=$?
    grep -E 'pause->Paused|resume->Running|create->Running|round-trip timings|runtime state matches|checkpoint artifact updated|pause/resume sandbox deleted' "$out" > "$E/$sample.log" || true
    cat "$E/$sample.log"
    if [[ -e "$E/$sample.cr" ]]; then cat "$E/$sample.cr"; fi
    if [[ $rc != 0 ]]; then
      grep -Eiv 'secret|authorization|credential|bearer|api.key|accesskey|password|token|\.headers' "$out" |tail -16 |cut -c1-225 || true
      if [[ -e "$W/$sample.err" ]];then
        grep -Eiv 'secret|authorization|credential|bearer|api.key|accesskey|password|token|\.headers' "$W/$sample.err" |tail -7|cut -c1-220 || true
      fi
      bash diagnostics.sh "$sample" |tee "$E/$sample.state"
      python3 finalize.py
      code=1
    else
      python3 read.py "$sample" || code=1
      bash diagnostics.sh summary
    fi
    if [[ "$mode" == fixed ]];then git -C "$OSB" apply -R "$FIX"; fi
    df -h / /var/lib/fast-sandbox
 done
done
exit "$code"
