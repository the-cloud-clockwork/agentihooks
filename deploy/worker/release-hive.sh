#!/usr/bin/env bash
set -euo pipefail

image="${1:?the hive worker image repository is required}"
release="${2:?the release tag is required}"
ref="${3:?the agentihooks revision is required}"
version="${release#v}"
candidate="$image:sha-$ref"

published() {
  local status
  if status="$(docker buildx imagetools inspect "$1" 2>&1 >/dev/null)"; then
    return 0
  elif [[ "$status" != *"not found"* ]]; then
    echo "$status" >&2
    exit 1
  fi
  return 1
}

if ! published "$image:$version" && ! published "$candidate"; then
  docker build -f deploy/worker/Dockerfile \
    --build-arg WORKER_IMAGE="ghcr.io/the-cloud-clockwork/agentihooks-worker:$version" \
    --build-arg AGENTIHOOKS_REF="$ref" \
    --build-arg AGENTIHOOKS_VERSION="$version" \
    --tag "$candidate" .
  docker run --rm --tmpfs /home/worker:uid=10001,gid=10001 --entrypoint bash "$candidate" \
    -c 'agentihooks init --profile engineer && grep -qx "<!-- profile: engineer -->" "$HOME/.claude/CLAUDE.md" && cd /opt/venv/lib/python3.12/site-packages && ls -d agentihooks-*.dist-info >&2 && test "$(echo agentihooks-*.dist-info)" = "agentihooks-'"$version"'.dist-info"'
  docker push "$candidate"
fi
bash docker/swarm-node/release.sh "$image" "$release" "$ref"
