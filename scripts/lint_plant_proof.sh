#!/usr/bin/env bash
set -euo pipefail

for count in $(seq 3); do
  printf '%s\n' "$count"
done
