#!/usr/bin/env bash
set -euo pipefail

dockerfile="$(dirname "$0")/Dockerfile"
docker="$(sed -n 's/^FROM docker:\([0-9.]*\)-dind$/\1/p' "$dockerfile")"
runner="$(sed -n 's/^FROM ghcr.io\/actions\/actions-runner:\([0-9.]*\) .*/\1/p' "$dockerfile")"
digest="$(sha256sum "$dockerfile")"
echo "${docker:?}-${runner:?}-${digest:0:12}"
