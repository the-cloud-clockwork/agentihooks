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
  local rule variant one=() two=() old=()
  read -ra rules <<< "$RULES"
  for rule in "${rules[@]}"; do
    one+=(--config "$rule"); two+=(--config "$rule")
    if [[ -e "$RUNNER_TEMP/grader/$rule" ]]; then
      two+=(--config "$RUNNER_TEMP/grader/$rule")
      if cmp -s "$rule" "$RUNNER_TEMP/grader/$rule"; then echo "same $rule"; else echo "differs $rule"; fi
    fi
  done
  old=("${two[@]:0:16}")
  for variant in two one old two one old; do
    local -n configs="$variant"
    local began="$EPOCHREALTIME" code=0
    semgrep scan --error --strict --timeout 30 --metrics off --x-ignore-semgrepignore-files --time --json --output "$RUNNER_TEMP/$variant.json" "${configs[@]}" tests > /dev/null 2>&1 || code=$?
    python -c 'import json,sys,collections
v,b,e,c,path=sys.argv[1:]
d=json.load(open(path)); t=d["time"]
print("PROFILE",v,"wall",round(float(e)-float(b),1),"exit",c,"files",len(d["paths"]["scanned"]),"findings",len(d["results"]),"keys",sorted(t),flush=True)
print("PROFILE",v,"phases",json.dumps(t.get("profiling_times")))
names=[r["id"] if isinstance(r,dict) else r for r in t.get("rules",[])]
s=collections.Counter()
for x in t.get("targets",[]):
    for n,m in zip(names,x.get("match_times",[])): s[n]+=m
print("PROFILE",v,"parse",round(sum(sum(x.get("parse_times",[])) for x in t.get("targets",[])),1),"run",round(sum(x.get("run_time",0) for x in t.get("targets",[])),1))
for n,m in s.most_common(): print("PROFILE",v,round(m,1),n)
for k in ("parsing_time","scanning_time","matching_time","tainting_time"):
    if k in t: print("PROFILE",v,k,json.dumps(t[k])[:700])
' "$variant" "$began" "$EPOCHREALTIME" "$code" "$RUNNER_TEMP/$variant.json" || true
    echo "PROFILE load $(cut -d' ' -f1-3 /proc/loadavg) cpus $(nproc)"
  done
}

parallel() {
  local mode pid status=0 started="$SECONDS" script
  local -a pids=()
  script="$(realpath "${BASH_SOURCE[0]}")"
  for mode in thread outage; do
    bash "$script" "$mode" > "$RUNNER_TEMP/guarded-$mode.log" 2>&1 &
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
  return "$status"
}

case "${1:-}" in
  thread | outage | parallel) "$1" ;;
  *) echo "usage: $0 thread|outage|parallel" >&2; exit 2 ;;
esac
