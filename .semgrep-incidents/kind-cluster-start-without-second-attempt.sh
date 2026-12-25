#!/usr/bin/env bash
set -euo pipefail

cluster=proof
node=node
# ruleid: kind-cluster-start-without-second-attempt
kind create cluster --name "$cluster" --image "$node" &
# ok: kind-cluster-start-without-second-attempt
bash "$(dirname "$0")/create-kind-cluster.sh" "$cluster" "$node" &
