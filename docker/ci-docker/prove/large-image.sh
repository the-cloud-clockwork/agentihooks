#!/usr/bin/env bash
set -Eeuo pipefail

nodes=$1
round=$2
data=${DATA:-/var/lib/docker}
own=off
[[ " $nodes " != *" this-box "* ]] || own=on
label="round $round, $SET, disk $own"
run="$RUNNER_TEMP/large"
read -ra features <<< "${FEATURES:-}"
store=not-started
registry=${LARGE%%/*}

in_sidecar() { docker exec -i large "$@"; }
flushes() { awk '{print FILENAME, $16}' /sys/block/loop*/stat; }
stalled() { sed -n 's/^some.*total=//p' /proc/pressure/io; }
timed() {
  local start
  phase=$1
  start=$(date +%s)
  shift
  "$@"
  took=$(($(date +%s) - start))
  echo "$label: $phase took $took s"
}
row() {
  local peaks elapsed
  peaks=$(awk '{if ($1 > anon) anon = $1; if ($2 > unsaved) unsaved = $2} END {printf "%d | %d", anon / 1048576, unsaved / 1048576}' "$RUNNER_TEMP/memory-large")
  elapsed=$(($(date +%s) - began))
  echo "| $round | $SET, $MEMORY | $own | $store | $1 | $2 | $3 | $4 | $peaks | $load | $(cut -d' ' -f1 /proc/loadavg) | $((($(stalled) - stall) / elapsed / 10000))% |" \
    >> "$RUNNER_TEMP/large-times.md"
}
ended() {
  local code=$? id
  trap - ERR
  id=$(docker inspect --format '{{.Id}}' large)
  if [[ "$(docker inspect --format '{{.State.OOMKilled}}' large)" == true ]]; then
    echo "$label: killed for memory in the $phase"
    docker run --rm --privileged alpine:3.22 dmesg | awk -v id="$id" '
      /invoked oom-killer/ {block = ""}
      {block = block $0 "\n"}
      /Memory cgroup out of memory/ {if (index(block, id)) printf "%s", block; block = ""}
    ' | grep -E 'oom-killer|(anon|file|file_dirty|file_writeback|kernel|slab|sock|shmem) [0-9]|usage|oom-kill:|out of memory' \
      | sed "s/^/$label: kernel: /" || true
    row "${pull:-killed}" "${build:-killed}" killed killed
    docker rm -f -v large
    exit 0
  fi
  docker inspect --format "$label: failed in the $phase, sidecar {{json .State}}" large
  docker logs --tail 50 large
  tail -n 30 "$RUNNER_TEMP/build.log"
  exit "$code"
}

flushes > "$RUNNER_TEMP/flushes-large"
load=$(cut -d' ' -f1 /proc/loadavg)
stall=$(stalled)
began=$(date +%s)
bytes=$(numfmt --from=iec-i "$MEMORY")
docker run -d --privileged --cgroupns=host --name large --cpus="$CPUS" --memory="$bytes" --memory-swap="$bytes" \
  -e NODE_NAME=this-box -e DOCKER_OWN_DISK_NODES="$nodes" -v "$run:/var/run" -v "$data" "$IMAGE" dockerd \
  ${DATA:+--data-root="$DATA"} "${features[@]}" --host=unix:///var/run/docker.sock --group=123 --registry-mirror=https://mirror.gcr.io \
  --insecure-registry="$registry" --mtu=1230 --default-network-opt=bridge=com.docker.network.driver.mtu=1230
timeout 60 sh -c 'until docker exec large docker info > /dev/null 2>&1; do sleep 1; done' \
  || { docker logs large; exit 1; }
store=$(in_sidecar docker info --format '{{.Driver}}')
[[ " ${features[*]} " != *" --feature=containerd-snapshotter=false "* || "$store" == overlay2 ]]
group=/sys/fs/cgroup$(in_sidecar cut -d: -f3 /proc/1/cgroup)
test "$(in_sidecar cat "$group/memory.max")" = "$bytes"
since=$(in_sidecar dmesg | tail -n 1 | sed 's/^\[ *\([0-9.]*\)\].*/\1/')
mount=$(in_sidecar awk -v data="$data" '$2 == data' /proc/mounts | tail -n 1)
echo "$label: mount: $mount"
if [[ "$own" == on ]]; then
  [[ "$mount" == /dev/loop*nobarrier* ]]
  loop=/sys/block/$(cut -d' ' -f1 <<< "${mount#/dev/}")/loop
  echo "$label: direct I/O $(in_sidecar cat "$loop/dio"), freed with the mount $(in_sidecar cat "$loop/autoclear")"
  test "$(in_sidecar cat "$loop/dio" "$loop/autoclear" | tr -d '\n')" = 11
else
  in_sidecar test ! -e "$data/disk.img"
fi

: > "$RUNNER_TEMP/build.log"
in_sidecar sh -c "for _ in \$(seq 1800); do sleep 1; awk '\$1 == \"anon\" {a = \$2} \$1 == \"file_dirty\" || \$1 == \"file_writeback\" {u += \$2} END {printf \"%.0f %.0f\\n\", a, u}' $group/memory.stat; done" \
  > "$RUNNER_TEMP/memory-large" 2> /dev/null < /dev/null &
phase=start
trap ended ERR
timed "pull of the runner image" in_sidecar docker pull -q "$LARGE"
pull=$took
in_sidecar docker pull -q alpine:3.22
timed "build of a 3 GB layer" in_sidecar docker build --progress=plain -t big - <<'DOCKERFILE' 2> "$RUNNER_TEMP/build.log"
FROM alpine:3.22
RUN dd if=/dev/urandom of=/big bs=1M count=3000 && sha256sum /big > /big.sum
DOCKERFILE
build=$took
grep -E ' (DONE|exporting|unpacking).*[0-9]s' "$RUNNER_TEMP/build.log" | sed "s/^/$label: build: /" || true
timed "read back" in_sidecar docker run --rm big sha256sum -c /big.sum
read_back=$took
timed "sync of the data root" in_sidecar sync -f "$data"
trap - ERR

echo "$label: inodes free and in all: $(in_sidecar stat -f -c '%d %c' "$data")"

echo "$label: memory events: $(in_sidecar cat "$group/memory.events" | tr '\n' ' ')"
echo "$label: memory peak: $(in_sidecar cat "$group/memory.peak") of $bytes"
echo "$label: cpu: $(in_sidecar grep -E 'usage_usec|throttled_usec' "$group/cpu.stat" | tr '\n' ' ')"
test "$(docker inspect --format '{{.State.Running}} {{.RestartCount}}' large)" = "true 0"
test "$(in_sidecar awk '$1 == "oom_kill" {print $2}' "$group/memory.events")" = 0
if [[ "$own" == on ]]; then
  device=$(cut -d' ' -f1 <<< "$mount")
  name=${device#/dev/}
  before=$(awk -v stat="/sys/block/$name/stat" '$1 == stat {n = $2} END {print n + 0}' "$RUNNER_TEMP/flushes-large")
  after=$(awk '{print $16}' "/sys/block/$name/stat")
  echo "$label: flush requests on $device: $before before the sidecar started, $after after the work"
  echo "$label: ext4 errors on $device: $(in_sidecar cat "/sys/fs/ext4/$name/errors_count")"
  errors=$(in_sidecar dmesg | awk -F'[][]' -v since="$since" -v name="$name" \
    '$2 + 0 > since + 0 && index($0, name) && tolower($0) ~ /error|lost/')
  echo "$label: kernel errors on $device: ${errors:-none}"
  test "$after" -eq "$before"
  test "$(in_sidecar cat "/sys/fs/ext4/$name/errors_count")" = 0
  test -z "$errors"
fi
row "$pull" "$build" "$read_back" "$(in_sidecar awk '$1 == "max" {print $2}' "$group/memory.events")"
docker rm -f -v large
