#!/usr/bin/env bash
set -euo pipefail

# ruleid: feature-hive-worker-start-install-env-scrub
python3 -m scripts.hive.linked_profiles
# ok: feature-hive-worker-start-install-env-scrub
"${install_env[@]}" python3 -m scripts.hive.linked_profiles
# ok: feature-hive-worker-start-install-env-scrub
echo "worker-hive: scripts.hive.linked_profiles failed" >&2
