#!/usr/bin/env bash
set -euo pipefail

CPUS=2
MEMORY=5Gi
bytes=$(numfmt --from=iec-i "$MEMORY")
registry=$(docker inspect --format '{{.NetworkSettings.Networks.bridge.IPAddress}}' registry):5000

in_sidecar() { docker exec -i layers "$@"; }
written() { in_sidecar awk '{printf "%.0f\n", $7 * 512 / 1000000}' "/sys/block/$disk/stat"; }
volatile_mounts() { in_sidecar grep -c '^overlay /var/lib/docker/.*volatile' /proc/mounts || true; }
start() {
  docker run -d --privileged --cgroupns=host --name layers --cpus="$CPUS" --memory="$bytes" --memory-swap="$bytes" \
    -e DOCKER_OWN_DISK=1 -e DOCKER_OVERLAY_VOLATILE="$1" -v "$RUNNER_TEMP/layers:/var/run" -v /var/lib/docker \
    "$IMAGE" dockerd --host=unix:///var/run/docker.sock --group=123 --feature=containerd-snapshotter=false \
    --registry-mirror=https://mirror.gcr.io --insecure-registry="$registry" --mtu=1230 \
    --default-network-opt=bridge=com.docker.network.driver.mtu=1230
  timeout 60 sh -c 'until docker exec layers docker info > /dev/null 2>&1; do sleep 1; done' \
    || { docker logs layers; exit 1; }
  disk=$(in_sidecar awk '$2 == "/var/lib/docker" {print $1}' /proc/mounts | tail -n 1)
  disk=${disk#/dev/}
  group=/sys/fs/cgroup$(in_sidecar cut -d: -f3 /proc/1/cgroup)
  test "$(in_sidecar docker info --format '{{.Driver}}')" = overlay2
}
stop() {
  if docker logs layers 2>&1 | grep -iE 'invalid argument|incompat'; then
    echo "a mount was refused"
    exit 1
  fi
  test "$(in_sidecar awk '$1 == "oom_kill" {print $2}' "$group/memory.events")" = 0
  test "$(in_sidecar cat "/sys/fs/ext4/$disk/errors_count")" = 0
  docker rm -f -v layers
}

table="$RUNNER_TEMP/volatile.md"
cat > "$table" <<'TABLE'
| Daemon | Pull MB | Three step build MB | Five containers MB | In all MB | Took s | Sidecar peak MiB of its limit |
|---|---|---|---|---|---|---|
TABLE
trap 'cat "$table" || true' EXIT
declare -A all
for volatile in 0 1; do
  start "$volatile"
  [[ "$volatile" == 1 ]] && name=volatile || name=shipped
  in_sidecar docker version --format "$name daemon: {{.Server.Version}} {{.Server.GitCommit}}"
  began=$(date +%s)
  first=$(written)
  in_sidecar docker pull -q "$registry/large:latest"
  pulled=$(written)
  printf 'FROM %s\nRUN echo 1 > /tmp/one\nRUN echo 2 > /tmp/two\nRUN cat /tmp/one /tmp/two > /tmp/three\n' "$registry/large:latest" \
    | in_sidecar docker build --no-cache -q -t steps -
  built=$(written)
  for _ in 1 2 3 4 5; do
    test "$(in_sidecar docker run --rm --entrypoint cat steps /tmp/three | wc -l)" = 2
  done
  ran=$(written)
  all[$name]=$((ran - first))
  in_sidecar docker run -d --name look alpine:3.22 sleep 600
  echo "$name: volatile layers while one container runs: $(volatile_mounts)"
  [[ "$volatile" == 1 && "$(volatile_mounts)" -gt 0 ]] || [[ "$volatile" == 0 && "$(volatile_mounts)" == 0 ]]
  echo "| $name | $((pulled - first)) | $((built - pulled)) | $((ran - built)) | ${all[$name]} | $(($(date +%s) - began)) | $(($(in_sidecar cat "$group/memory.peak") / 1048576)) of $((bytes / 1048576)) |" >> "$table"
  [[ "$volatile" == 1 ]] || stop
done

in_sidecar sh -eu <<'EOF'
echo "== create once, start three times"
docker create --name again alpine:3.22 sh -c 'echo a >> /n; cat /n'
docker start -a again
docker start -a again
test "$(docker start -a again | wc -l)" = 3

echo "== restart, stop, start, kill, start"
docker run -d --name kept alpine:3.22 sh -c 'echo x >> /n; exec sleep 600'
docker restart -t 0 kept
docker stop -t 0 kept
docker start kept
docker kill kept
docker start kept
test "$(docker exec kept cat /n | wc -l)" = 4

echo "== copy into and out of a stopped container, commit"
docker create --name copied alpine:3.22 cat /etc/given
echo given > /tmp/given
docker cp /tmp/given copied:/etc/given
test "$(docker start -a copied)" = given
docker cp copied:/etc/given /tmp/back
cmp /tmp/given /tmp/back
docker commit copied made
test "$(docker run --rm made cat /etc/given)" = given

echo "== a build of 20 copy steps, then one that reuses them"
mkdir -p /tmp/many && cd /tmp/many
echo 'FROM alpine:3.22' > Dockerfile
for n in $(seq 20); do
  echo "$n" > "f$n"
  echo "COPY f$n /d/" >> Dockerfile
  echo "RUN test \$(ls /d | wc -l) = $n" >> Dockerfile
done
docker build --no-cache -q -t many .
echo 'RUN cat /d/f1 /d/f20 > /ends' >> Dockerfile
docker build -q -t many .
test "$(docker run --rm many cat /ends | wc -l)" = 2

echo "== a builder of its own loads its image"
docker buildx create --name own --driver docker-container --bootstrap
printf 'FROM alpine:3.22\nRUN echo loaded > /made\n' | docker buildx build --builder own --load -t loaded -
test "$(docker run --rm loaded cat /made)" = loaded
docker buildx rm own

echo "== a database keeps its rows over stop and kill"
docker run -d --name db -e POSTGRES_HOST_AUTH_METHOD=trust -e PGDATA=/pg postgres:17-alpine
ask() { docker exec db psql -h 127.0.0.1 -U postgres -tAc "$1"; }
up() {
  for _ in $(seq 90); do
    ! ask 'select 1' > /dev/null 2>&1 || return 0
    sleep 1
  done
  return 1
}
sum='select count(*), md5(string_agg(h, chr(44) order by g)) from t'
up
ask 'create table t as select g, md5(g::text) h from generate_series(1, 200000) g'
rows=$(ask "$sum")
docker stop db
docker start db
up
test "$rows" = "$(ask "$sum")"
docker kill db
docker start db
up
test "$rows" = "$(ask "$sum")"

echo "== one container restarted 50 times"
docker run -d --name often alpine:3.22 sh -c 'echo x >> /n; exec sleep 600'
for _ in $(seq 50); do docker restart -t 0 often > /dev/null; done
test "$(docker exec often cat /n | wc -l)" = 51
docker ps -aq | xargs docker rm -f -v > /dev/null
EOF

export DOCKER_HOST="unix://$RUNNER_TEMP/layers/docker.sock"
kind create cluster --name volatile --wait 180s
kind load docker-image many --name volatile
docker exec volatile-control-plane crictl images | grep many
kind delete cluster --name volatile
unset DOCKER_HOST
stop
test "${all[volatile]}" -lt "${all[shipped]}"
