#!/usr/bin/env bash
set -euo pipefail

folder="$RUNNER_TEMP/beside-upload-$(printf '%s' "$ARTIFACT" | sha256sum | cut -c1-16)"

case "$1" in
  start)
    mkdir -p "$folder"
    UPLOADER="$(dirname "$RUNNER_WORKSPACE")/_actions/actions/upload-artifact/v4/dist/upload/index.js"
    [[ -f "$UPLOADER" ]]
    export UPLOADER
    setsid bash "$0" run < /dev/null > "$folder/log" 2>&1 &
    echo "$!" > "$folder/pid"
    ;;
  run)
    status=0
    env GITHUB_OUTPUT= \
      "INPUT_NAME=$ARTIFACT" \
      "INPUT_PATH=$PATHS" \
      "INPUT_RETENTION-DAYS=$RETENTION_DAYS" \
      "INPUT_INCLUDE-HIDDEN-FILES=true" \
      "INPUT_IF-NO-FILES-FOUND=error" \
      "INPUT_COMPRESSION-LEVEL=6" \
      "INPUT_OVERWRITE=true" \
      timeout --kill-after=10 "${UPLOAD_SECONDS:-240}" "$NODE" -e 'require(process.env.UPLOADER)' || status=$?
    echo "$status" > "$folder/status.next"
    mv "$folder/status.next" "$folder/status"
    ;;
  take)
    pid="$(cat "$folder/pid" 2> /dev/null || true)"
    while [[ -n "$pid" && ! -s "$folder/status" ]] && grep -q '^State:[[:space:]]*[^ZX[:space:]]' "/proc/$pid/status" 2> /dev/null; do sleep 0.2; done
    sed 's/^::/  /' "$folder/log" 2> /dev/null || true
    if [[ -s "$folder/status" && "$(< "$folder/status")" == 0 ]]; then
      echo "arrived=true" >> "$GITHUB_OUTPUT"
    else
      echo "::warning title=Upload beside the steps::$ARTIFACT did not arrive beside the steps; uploading it now."
      if [[ -n "$pid" ]]; then kill -KILL -- "-$pid" 2> /dev/null || true; fi
    fi
    ;;
esac
