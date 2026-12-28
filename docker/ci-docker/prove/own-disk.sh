#!/usr/bin/env bash
set -euo pipefail

wait_for_docker() {
  timeout 60 sh -c "until docker exec $1 docker info > /dev/null 2>&1; do sleep 1; done" || { docker logs "$1"; exit 1; }
}

echo "== its daemon starts every runner Node inside a job container"
docker run -d --privileged --name sidecar "$IMAGE" dockerd \
  --host=unix:///var/run/docker.sock --registry-mirror=https://mirror.gcr.io --mtu=1230
wait_for_docker sidecar
docker exec sidecar sh -euc '
  for node in /home/runner/externals/node*; do
    case "$node" in
      *_alpine) base=alpine:3.22 ;;
      *) base=debian:12-slim ;;
    esac
    docker run --rm -v /home/runner/externals:/__e:ro "$base" "/__e/${node##*/}/bin/node" --version
  done
'

echo "== with the switch off its data stays where Docker keeps it"
docker exec sidecar sh -euc '
  test "$(awk "\$2 == \"/var/lib/docker\"" /proc/mounts | wc -l)" -eq 1
  test ! -e /var/lib/docker/disk.img
'
docker exec sidecar docker run --rm alpine:3.22 grep SigIgn /proc/self/status | tee "$RUNNER_TEMP/ignored"
docker rm -f -v sidecar

echo "== with the switch on its data is on a disk of its own"
awk '{print FILENAME, $16}' /sys/block/loop*/stat > "$RUNNER_TEMP/flushes"
docker run -d --privileged --name sidecar -e DOCKER_OWN_DISK=1 \
  -v "$RUNNER_TEMP/sidecar:/var/run" -v /home/runner/_work:/home/runner/_work \
  -v sidecar-data:/var/lib/dind "$IMAGE" dockerd \
  --host=unix:///var/run/docker.sock --group=123 --data-root=/var/lib/dind \
  --registry-mirror=https://mirror.gcr.io --mtu=1230 \
  --default-network-opt=bridge=com.docker.network.driver.mtu=1230
wait_for_docker sidecar
line=$(docker exec sidecar awk '$2 == "/var/lib/dind"' /proc/mounts | tail -n 1)
echo "mount: $line"
[[ "$line" == /dev/loop*" ext4 "*nobarrier* ]]
disk=$(cut -d' ' -f1 <<< "$line")
stat="/sys/block/${disk#/dev/}/stat"
test "$(docker exec sidecar cat "/sys/block/${disk#/dev/}/loop/dio")" = 1
before=$(awk -v stat="$stat" '$1 == stat {n = $2} END {print n + 0}' "$RUNNER_TEMP/flushes")

echo "== containers restart, take files and build on that disk"
docker exec -i sidecar sh -eu <<'EOF'
docker run --rm alpine:3.22 dd if=/dev/zero of=/f bs=1M count=256 conv=fsync
docker run -d --name again alpine:3.22 sleep 600
docker restart -t 0 again
docker create --name copied alpine:3.22 cat /etc/given
echo given > /tmp/given
docker cp /tmp/given copied:/etc/given
test "$(docker start -a copied)" = given
docker rm -f again copied
mkdir /tmp/b
echo a > /tmp/b/a
echo b > /tmp/b/b
printf 'FROM alpine:3.22\nCOPY a b /d/\nRUN test -s /d/b\n' > /tmp/b/Dockerfile
docker build --no-cache /tmp/b
docker buildx create --name own --driver docker-container --bootstrap
docker buildx build --builder own --no-cache /tmp/b
docker buildx rm own
EOF

echo "== its containers ignore the same signals and leave no dead process"
docker exec sidecar docker run --rm alpine:3.22 grep SigIgn /proc/self/status | diff "$RUNNER_TEMP/ignored" -
sleep 2
docker exec sidecar ps -o pid,ppid,stat,comm
test "$(docker exec sidecar ps -o stat | grep -c '^Z')" = 0

echo "== a kind cluster runs on that disk"
export DOCKER_HOST="unix://$RUNNER_TEMP/sidecar/docker.sock"
kind create cluster --name own-disk --wait 180s
in_node() { docker exec own-disk-control-plane kubectl --kubeconfig=/etc/kubernetes/admin.conf "$@"; }
in_node wait --for=condition=Ready node --all --timeout=60s
in_node -n kube-system rollout status deployment/coredns --timeout=120s
kind delete cluster --name own-disk
unset DOCKER_HOST

echo "== new files after deletes, on its disk and on one with the usual block groups"
bash "$(dirname "$0")/many-files.sh"

echo "== none of it forced a write to the drive of the machine; the barrier mount shows that the counter counts"
flushes() { docker exec sidecar awk '{print $16}' "$stat"; }
after=$(flushes)
echo "flush requests: $before before the sidecar started, $after after the work"
test "$after" -eq "$before"
docker exec sidecar mount -t ext4 -o remount,barrier "$disk" /var/lib/dind
docker exec sidecar dd if=/dev/zero of=/var/lib/dind/control bs=4k count=1 conv=fsync
control=$(flushes)
echo "flush requests after one fsync with barriers: $control"
test "$control" -gt "$after"

echo "== a killed sidecar finds its images again, one told to end starts on a new disk"
docker kill sidecar
docker start sidecar
wait_for_docker sidecar
docker exec sidecar docker run --rm --pull=never alpine:3.22 true
docker restart sidecar
wait_for_docker sidecar
test -z "$(docker exec sidecar docker images -q)"
docker exec sidecar docker run --rm alpine:3.22 true

echo "== only its own disk can be dropped"
docker exec sidecar sh -c 'drop-disk "$(losetup -f)" /dev/shm 2>&1; test $? = 1' | tee "$RUNNER_TEMP/refused"
grep -q 'is not on' "$RUNNER_TEMP/refused"
docker rm -f -v sidecar
