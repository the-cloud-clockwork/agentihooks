#!/usr/bin/env bash
set -euo pipefail

lock="${1:-scripts/packaging/brain.lock}"
cache="${2:-/opt/ci-lab/brain-cache}"
read -r name at archive checksum extra < "$lock"
[[ "$name" == agentibrain && "$at" == @ && "$checksum" =~ ^--hash=sha256:[a-f0-9]{64}$ && -z "$extra" ]]
digest="${checksum#--hash=sha256:}"
curl --fail --location --retry 3 --output "$cache/$digest.tar.gz" "$archive"
printf '%s  %s\n' "$digest" "$cache/$digest.tar.gz" | sha256sum --check
cp "$lock" "$cache/brain.lock"
sha256sum "$lock" | cut -d ' ' -f 1 > "$cache/lockfile.sha256"
cp "$cache/lockfile.sha256" "$cache/warmed-lock"
