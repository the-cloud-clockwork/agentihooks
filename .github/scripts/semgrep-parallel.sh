#!/usr/bin/env bash
set -euo pipefail

declare -A began=() ended=() codes=() running=()
groups=()
script=""
work=""
modes="${MODES-own baseline}"

source "$(dirname "${BASH_SOURCE[0]}")/semgrep-concurrency.sh"

own() {
  local copy code=0 report="$RUNNER_TEMP/semgrep-own.json"
  copy="$(mktemp -d -p "$RUNNER_TEMP")"
  cp -r "$RULES" "$copy/rules"
  : > "$copy/.semgrepignore"
  (cd "$copy" && semgrep --metrics off --test --strict --config rules rules)
  semgrep scan --error --strict --timeout 30 --metrics off --json-output="$report" --config "$RUNNER_TEMP/grader/$RULES" --config "$RULES" . || code=$?
  if [[ "$code" != 0 ]]; then
    jq -r '.errors[]? | "Semgrep error: \(.type | if type == "array" then .[0] else . end) in \(.path // "no file"): \(.message // "no message")"' "$report" >&2 ||
      echo "Semgrep left no readable report in $report" >&2
  fi
  return "$code"
}

covered() {
  local path
  for path in "$@"; do
    if ! jq -e --arg path "$path" 'any(.paths.scanned[]?; . == $path)' "$report" > /dev/null; then
      echo "Semgrep did not scan $path" >&2
      return 1
    fi
  done
}

pack() {
  local sum=""
  read -r sum < "$CI_LAB_RULE_PACKS/$1" || true
  if [[ -z "$sum" ]] || ! sha256sum --check --status <<< "$sum  $CI_LAB_RULE_PACKS/$sum.yml"; then
    echo "The node cache holds no whole Semgrep rule pack p/$1 under $CI_LAB_RULE_PACKS" >&2
    return 1
  fi
  echo "Rule pack p/$1 from the node cache: $sum" >&2
  echo "$CI_LAB_RULE_PACKS/$sum.yml"
}

baseline() {
  local config rule folder listed changed code=0 args=() helpers=() late=() report="$RUNNER_TEMP/semgrep.json"
  listed="$(python3 "$(dirname "${BASH_SOURCE[0]}")/../../scripts/ci_test_helpers.py" .)"
  [[ -z "$listed" ]] || mapfile -t helpers <<< "$listed"
  echo "CI helpers listed under tests: ${#helpers[@]}: ${helpers[*]}"
  changed=""
  if ((${#helpers[@]})); then changed="$(git diff --name-only "$BASE" -- "${helpers[@]}")"; fi
  helpers=()
  [[ -z "$changed" ]] || mapfile -t helpers <<< "$changed"
  for config in $CONFIGS; do
    if [[ -n "${CI_LAB_RULE_PACKS:-}" && "$config" == p/* ]]; then config="$(pack "${config#p/}")" || return 1; fi
    args+=(--config "$config")
  done
  args+=(--config "$RUNNER_TEMP/grader/.semgrep-incidents")
  for rule in $EXCLUDE_RULES; do args+=(--exclude-rule "$rule"); done
  if [[ -n "${CI_LAB_RULE_PACKS:-}" ]]; then
    folder="${CI_LAB_RULE_PACKS#/}"
    folder="${folder//\//.}"
    for rule in $EXCLUDE_RULES; do args+=(--exclude-rule "${folder//[^a-zA-Z0-9._-]/}.$rule"); done
  fi
  scan() {
    semgrep scan --error --strict --verbose --timeout "$TIMEOUT" --metrics off "${args[@]}" --baseline-commit "$BASE" --json-output="$report" "$@"
  }
  scan || code=$?
  if [[ "$code" != 0 ]] && jq -e '(.results | length) == 0 and (.errors | length) > 0 and all(.errors[]; .type == "Timeout")' "$report" > /dev/null 2>&1; then
    echo "Semgrep timed out with no other error, scanning once more: $(jq -r '[.errors[] | "\(.rule_id) on \(.path)"] | unique | join(", ")' "$report")" >&2
    listed="$(jq -r 'if all(.errors[]; .path) then [.errors[].path] | unique[] else empty end' "$report")"
    [[ -z "$listed" ]] || mapfile -t late <<< "$listed"
    code=0
    scan "${late[@]}" || code=$?
    [[ "$code" != 0 ]] || covered "${late[@]}" || code=2
  fi
  if [[ "$code" == 0 ]] && ! jq -e '(.results | type) == "array" and (.errors | type) == "array"' "$report" > /dev/null 2>&1; then
    echo "Semgrep passed but wrote no valid report to $report" >&2
    code=1
  fi
  if [[ "$code" == 0 ]] && ((${#helpers[@]})); then
    echo "Scanning the changed CI helpers past .semgrepignore: ${helpers[*]}"
    report="$RUNNER_TEMP/semgrep-helpers.json"
    semgrep scan --error --strict --verbose --timeout "$TIMEOUT" --metrics off "${args[@]}" --x-ignore-semgrepignore-files --baseline-commit "$BASE" --json-output="$report" "${helpers[@]}" || code=$?
    [[ "$code" != 0 ]] || covered "${helpers[@]}" || code=2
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
  zero="$(micros "${began[own]:-${began[baseline]:-$EPOCHREALTIME}}")"
  for mode in $modes; do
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
  local mode pid code
  script="$(realpath "${BASH_SOURCE[0]}")"
  work="$(mktemp -d -p "$RUNNER_TEMP")"
  trap finish EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  if [[ " $modes " == *" baseline "* ]]; then git worktree add --quiet --detach "$work/tree" HEAD; fi
  for mode in $modes; do
    if [[ -n "${began[$mode]:-}" ]]; then
      echo "MODES names the scan $mode twice" >&2
      exit 2
    fi
    case "$mode" in
      own) start own "$PWD" ;;
      baseline) start baseline "$work/tree" ;;
      *)
        echo "MODES names no scan $mode" >&2
        exit 2
        ;;
    esac
  done
  if ((${#running[@]} == 0)); then
    echo "MODES names no scan" >&2
    exit 2
  fi
  while ((${#running[@]})); do
    pid=""
    code=0
    wait -n -p pid "${!running[@]}" || code=$?
    ended[${running[$pid]}]="$EPOCHREALTIME"
    codes[${running[$pid]}]="$code"
    unset "running[$pid]"
  done
  for code in "${codes[@]}"; do
    [[ "$code" == 0 || "$code" == 124 && "${RUN_AGAIN:-}" == true ]] || return 1
  done
  for mode in "${!codes[@]}"; do
    [[ "${codes[$mode]}" == 124 ]] || continue
    echo "::warning::The $mode scan ran out of time without a finding; it runs once more"
    echo "$mode=true" >> "$GITHUB_OUTPUT"
  done
}

case "${1:-}" in
  own | baseline | parallel) "$1" ;;
  *)
    echo "usage: $0 own|baseline|parallel" >&2
    exit 2
    ;;
esac
