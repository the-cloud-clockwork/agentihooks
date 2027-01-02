#!/usr/bin/env bash
set -euo pipefail

thread() {
  local base grader=scripts/ci_thread_patches.py
  base="$(git merge-base "$BASE" HEAD)"
  if [[ -f "$RUNNER_TEMP/grader/$grader" ]]; then grader="$RUNNER_TEMP/grader/$grader"; fi
  python "$grader" --root "$PWD" --base "$base" --report "$RUNNER_TEMP/thread-patches.json" \
    --rule .semgrep-incidents/hive-thread-mock-alive-leaks.yml \
    --rule "$RUNNER_TEMP/grader/.semgrep-incidents/hive-thread-mock-alive-leaks.yml"
}

outage() {
  local rule graded args=()
  read -ra rules <<< "$RULES"
  for rule in "${rules[@]}"; do
    graded="$RUNNER_TEMP/grader/$rule"
    if ! cmp -s "$rule" "$graded"; then args+=(--config "$rule"); fi
    if [[ -e "$graded" ]]; then args+=(--config "$graded"); fi
  done
  semgrep scan --error --strict --timeout 30 --metrics off --x-ignore-semgrepignore-files "${args[@]}" tests
}

bounded() {
  local code=0
  timeout --kill-after="${WORKER_GRACE:-5}" "${WORKER_SECONDS:-420}" bash "$1" "$2" || code=$?
  echo "$code" > "$RUNNER_TEMP/guarded-$2.code"
  return "$code"
}

only_out_of_time() {
  local mode code outcome=1
  for mode in thread outage; do
    code="$(cat "$RUNNER_TEMP/guarded-$mode.code")"
    if [[ "$code" == 124 ]]; then outcome=0; elif [[ "$code" != 0 ]]; then return 1; fi
  done
  return "$outcome"
}

parallel() {
  local mode pid status=0 started="$SECONDS" script
  local -a pids=()
  script="$(realpath "${BASH_SOURCE[0]}")"
  for mode in thread outage; do
    bounded "$script" "$mode" > "$RUNNER_TEMP/guarded-$mode.log" 2>&1 &
    pids+=("$!")
  done
  for pid in "${pids[@]}"; do
    wait "$pid" || status=1
  done
  for mode in thread outage; do
    echo "::group::$mode guarded scan"
    cat "$RUNNER_TEMP/guarded-$mode.log"
    echo "::endgroup::"
  done
  echo "guarded scans wall time: $((SECONDS - started)) s"
  if [[ "$status" != 0 && "${RUN_AGAIN:-}" == true ]] && only_out_of_time; then
    echo "::warning::A guarded scan ran out of time without a finding; it runs once more"
    echo "late=true" >> "$GITHUB_OUTPUT"
    status=0
  fi
  return "$status"
}

case "${1:-}" in
  thread | outage | parallel) "$1" ;;
  *) echo "usage: $0 thread|outage|parallel" >&2; exit 2 ;;
esac
