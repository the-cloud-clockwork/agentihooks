#!/usr/bin/env bash
set -euo pipefail

registry=$(docker inspect --format '{{.NetworkSettings.Networks.bridge.IPAddress}}' registry):5000

in_sidecar() { docker exec -i ending "$@"; }
written() { awk '{printf "%.0f\n", $7 * 512 / 1000000}' "/sys/block/$name/stat"; }
settled() {
  local now last=-1
  now=$(written)
  while [[ "$now" != "$last" ]]; do
    sleep 1
    last=$now
    now=$(written)
  done
  echo "$now"
}

table="$RUNNER_TEMP/pod-end.md"
cat > "$table" <<'TABLE'
| Image store | Container left | Disk at the end | Written before the signal MB | Written from the signal on MB | End took s |
|---|---|---|---|---|---|
TABLE
trap 'cat "$table" || true' EXIT
declare -A end
for round in "containerd none 0" "containerd none 1" "containerd running 0" "containerd running 1" \
  "classic running 0" "classic running 1"; do
  read -r store left drop <<< "$round"
  feature=()
  [[ "$store" != classic ]] || feature=(--feature=containerd-snapshotter=false)
  docker run -d --privileged --name ending -e DOCKER_OWN_DISK=1 -e DOCKER_DISK_DROP="$drop" \
    -v "$RUNNER_TEMP/ending:/var/run" -v /var/lib/dind "$IMAGE" dockerd \
    --host=unix:///var/run/docker.sock --data-root=/var/lib/dind "${feature[@]}" \
    --registry-mirror=https://mirror.gcr.io --insecure-registry="$registry" --mtu=1230
  timeout 60 sh -c 'until docker exec ending docker info > /dev/null 2>&1; do sleep 1; done' \
    || { docker logs ending; exit 1; }
  device=$(in_sidecar awk '$2 == "/var/lib/dind" {print $1}' /proc/mounts | tail -n 1)
  name=${device#/dev/}
  docker run -d --privileged --name holder alpine:3.22 \
    sh -c "[ -b $device ] || mknod $device b 7 ${name#loop}; exec sleep 3600 < $device"
  start=$(written)

  in_sidecar docker pull -q "$registry/large:latest"
  in_sidecar docker build -q -t big - <<'DOCKERFILE'
FROM alpine:3.22
RUN dd if=/dev/urandom of=/big bs=1M count=3000
DOCKERFILE
  if [[ "$left" == running ]]; then
    in_sidecar docker run -d --name left alpine:3.22 \
      sh -c 'dd if=/dev/urandom of=/left bs=1M count=2000 && touch /done && exec sleep 3600'
    timeout 120 sh -c 'until docker exec ending docker exec left test -e /done; do sleep 1; done'
  fi

  before=$(written)
  since=$(date +%s%N)
  docker stop -t 30 ending
  ended=$(date +%s%N)
  took=$(((ended - since) / 100000000))
  test "$(docker inspect --format '{{.State.ExitCode}}' ending)" = 0
  after=$(settled)
  end["$store $left $drop"]=$((after - before))
  [[ "$drop" == 1 ]] && how=dropped || how=saved
  echo "| $store | $left | $how | $((before - start)) | $((after - before)) | $((took / 10)).$((took % 10)) |" >> "$table"
  docker run --rm --privileged alpine:3.22 dmesg | grep -F "$name)" | tail -n 5 | sed "s/^/$left, $how: kernel: /" || true
  docker rm -f holder
  docker rm -f -v ending
done
test "${end["containerd running 0"]}" -gt 1000
test "${end["containerd running 1"]}" -lt 300
test "${end["containerd none 1"]}" -lt 300
test "${end["classic running 1"]}" -lt 300
