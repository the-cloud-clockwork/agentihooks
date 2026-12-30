#!/usr/bin/env bash
set -euo pipefail

here=$(dirname "$0")
docker run -d --name registry -p 5000:5000 registry:2.8.3
docker pull -q "$LARGE_SOURCE"
docker tag "$LARGE_SOURCE" localhost:5000/large:latest
docker push -q localhost:5000/large:latest
LARGE="$(docker inspect --format '{{.NetworkSettings.Networks.bridge.IPAddress}}' registry):5000/large:latest"
export LARGE

times="$RUNNER_TEMP/large-times.md"
cat > "$times" <<'TABLE'
| Round | Sidecar | Own disk | Image store | Pull s | Build s | Read s | Limit hit | Programs peak MiB | Unsaved peak MiB | Load before | Load after | Box stalled on I/O |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
TABLE
trap 'cat "$times" || true' EXIT
off="other-box"
on="other-box this-box"
for ((round = 1; round <= ROUNDS; round++)); do
  order=("$off" "$on")
  ((round % 2)) || order=("$on" "$off")
  for layout in "small 2 5Gi - --feature=containerd-snapshotter=false" "large 8 8Gi /var/lib/dind --feature=containerd-snapshotter=false"; do
    read -r SET CPUS MEMORY DATA FEATURES <<< "$layout"
    [[ "$DATA" != - ]] || DATA=
    export SET CPUS MEMORY DATA FEATURES
    for nodes in "${order[@]}"; do
      bash "$here/large-image.sh" "$nodes" "$round"
    done
  done
done
if grep -q killed "$times"; then
  echo "a sidecar was killed for memory"
  exit 1
fi
