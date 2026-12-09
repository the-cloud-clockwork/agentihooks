#!/usr/bin/env bash
set -euo pipefail

declare -A began=() ended=() codes=() running=()
groups=()
script=""
work=""

fixtures() {
  local scanner shebang interpreter=()
  scanner="$(type -P semgrep)"
  IFS= read -r shebang < "$scanner"
  read -r -a interpreter <<< "${shebang#\#!}"
  "${interpreter[@]}" - "$scanner" "$@" <<'PY'
import multiprocessing
import os
import runpy
import sys
from unittest.mock import patch

sys.argv = sys.argv[1:]
with patch.object(multiprocessing, "cpu_count", return_value=int(os.environ["CI_LAB_UNIT_SLOTS"])):
    runpy.run_path(sys.argv[0], run_name="__main__")
PY
}

semgrep() {
  local arg
  if [[ -z "${CI_LAB_UNIT_SLOTS:-}" ]]; then
    command semgrep "$@"
    return
  fi
  if [[ "${1:-}" == scan ]]; then
    command semgrep "$@" --jobs "$CI_LAB_UNIT_SLOTS"
    return
  fi
  for arg in "$@"; do
    if [[ "$arg" == --test || "$arg" == test ]]; then
      fixtures "$@"
      return
    fi
  done
  command semgrep "$@"
}

own() {
  local copy
  copy="$(mktemp -d -p "$RUNNER_TEMP")"
  cp -r "$RULES" "$copy/rules"
  : > "$copy/.semgrepignore"
  (cd "$copy" && semgrep --metrics off --test --strict --config rules rules)
  semgrep scan --error --strict --timeout 30 --metrics off --config "$RUNNER_TEMP/grader/$RULES" --config "$RULES" .
}

baseline() {
  local config rule code=0 args=() report="$RUNNER_TEMP/semgrep.json"
  for config in $CONFIGS; do args+=(--config "$config"); done
  args+=(--config "$RUNNER_TEMP/grader/.semgrep-incidents")
  for rule in $EXCLUDE_RULES; do args+=(--exclude-rule "$rule"); done
  scan() {
    semgrep scan --error --strict --verbose --timeout "$TIMEOUT" --metrics off "${args[@]}" --baseline-commit "$BASE" --json-output="$report"
  }
  scan || code=$?
  if [[ "$code" != 0 ]] && jq -e '(.results | length) == 0 and (.errors | length) > 0 and all(.errors[]; .type == "Timeout")' "$report" > /dev/null 2>&1; then
    echo "Semgrep timed out with no other error, scanning once more: $(jq -r '[.errors[] | "\(.rule_id) on \(.path)"] | unique | join(", ")' "$report")" >&2
    code=0
    scan || code=$?
  fi
  if [[ "$code" == 0 ]] && ! jq -e '(.results | type) == "array" and (.errors | type) == "array"' "$report" > /dev/null 2>&1; then
    echo "Semgrep passed but wrote no valid report to $report" >&2
    code=1
  fi
  return "$code"
}

start() {
  began[$1]="$EPOCHREALTIME"
  (cd "$2" && exec timeout --kill-after="$WORKER_GRACE" "$WORKER_SECONDS" bash "$script" "$1") > "$work/$1.log" 2>&1 &
  running[$!]="$1"
  groups+=("$!")
}

micros() {
  echo "${1/[.,]/}"
}

seconds() {
  printf '%d.%d' "$(($1 / 1000000))" "$(($1 % 1000000 / 100000))"
}

state() {
  case "$1" in
    0) echo "passed" ;;
    124) echo "timed out at its $WORKER_SECONDS s deadline" ;;
    137) echo "killed $WORKER_GRACE s after its deadline" ;;
    cancelled) echo "cancelled" ;;
    *) echo "failed with exit $1" ;;
  esac
}

cgroup() {
  cat "/sys/fs/cgroup/$1" 2> /dev/null || echo unknown
}

report() {
  local mode zero first last
  zero="$(micros "${began[own]:-$EPOCHREALTIME}")"
  for mode in own baseline; do
    if [[ -z "${began[$mode]:-}" ]]; then
      echo "$mode worker: not started"
      continue
    fi
    first="$(micros "${began[$mode]}")"
    last="$(micros "${ended[$mode]}")"
    echo "$mode worker: $(state "${codes[$mode]}"), ran from $(seconds $((first - zero))) s to $(seconds $((last - zero))) s, $(seconds $((last - first))) s"
  done
  if [[ -n "${ended[own]:-}" && -n "${ended[baseline]:-}" ]]; then
    first="$(micros "${began[baseline]}")"
    last="$(micros "${ended[own]}")"
    (($(micros "${ended[baseline]}") < last)) && last="$(micros "${ended[baseline]}")"
    echo "workers overlapped for $(seconds $((last > first ? last - first : 0))) s"
  fi
  echo "runner: $(nproc) cores, cpu.max $(cgroup cpu.max), memory.max $(cgroup memory.max), memory.peak $(cgroup memory.peak)"
}

finish() {
  local status=$? pid mode
  set +e
  trap '' INT TERM
  for pid in "${!running[@]}"; do kill -TERM "$pid" 2> /dev/null; done
  for pid in "${groups[@]}"; do kill -TERM -- "-$pid" 2> /dev/null; done
  for pid in "${!running[@]}"; do
    wait "$pid" 2> /dev/null
    ended[${running[$pid]}]="$EPOCHREALTIME"
    codes[${running[$pid]}]="cancelled"
  done
  for pid in "${groups[@]}"; do kill -KILL -- "-$pid" 2> /dev/null; done
  if [[ -e "$work/tree" ]]; then
    git worktree remove --force "$work/tree" > /dev/null 2>&1 || echo "left the private tree $work/tree behind" >&2
  fi
  for mode in own baseline; do
    [[ -e "$work/$mode.log" ]] || continue
    echo "::group::$mode worker log"
    cat "$work/$mode.log"
    echo "::endgroup::"
  done
  report
  rm -rf "$work" || echo "left $work behind" >&2
  exit "$status"
}

parallel() {
  local pid code
  script="$(realpath "${BASH_SOURCE[0]}")"
  work="$(mktemp -d -p "$RUNNER_TEMP")"
  trap finish EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  git worktree add --quiet --detach "$work/tree" HEAD
  start own "$PWD"
  start baseline "$work/tree"
  while ((${#running[@]})); do
    pid=""
    code=0
    wait -n -p pid "${!running[@]}" || code=$?
    ended[${running[$pid]}]="$EPOCHREALTIME"
    codes[${running[$pid]}]="$code"
    unset "running[$pid]"
  done
  [[ "${codes[own]}" == 0 && "${codes[baseline]}" == 0 ]]
}

if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then return; fi

case "${1:-}" in
  own | baseline | parallel) "$1" ;;
  *)
    echo "usage: $0 own|baseline|parallel" >&2
    exit 2
    ;;
esac
