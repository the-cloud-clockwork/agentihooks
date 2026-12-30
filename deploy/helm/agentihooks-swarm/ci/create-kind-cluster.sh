#!/usr/bin/env bash
set -euo pipefail

cluster="$1"
node="$2"
shift 2
if [[ " $* " != *" --config "* ]]; then
  set -- "$@" --config "$(dirname "$0")/kind-cluster.yaml"
fi
if ! kind create cluster --name "$cluster" --image "$node" "$@"; then
  printf 'Cluster %s did not start, deleting it and trying once more\n' "$cluster" >&2
  kind delete cluster --name "$cluster"
  kind create cluster --name "$cluster" --image "$node" "$@"
fi
