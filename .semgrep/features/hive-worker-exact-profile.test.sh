#!/usr/bin/env bash
set -euo pipefail

# ruleid: feature-hive-worker-exact-profile
"${install_env[@]}" agentihooks init --profile "$worker_profile"
# ok: feature-hive-worker-exact-profile
"${install_env[@]}" agentihooks init --profile "$worker_profile" --exact-profile
# ruleid: feature-hive-worker-exact-profile
if (( ${#bundle[@]} )) && ! "${install_env[@]}" agentihooks init "${bundle[@]}" --profile "$worker_profile"; then
  bundle=()
fi
# ok: feature-hive-worker-exact-profile
if (( ${#bundle[@]} )) && ! "${install_env[@]}" agentihooks init "${bundle[@]}" --profile "$worker_profile" --exact-profile; then
  bundle=()
fi
# ok: feature-hive-worker-exact-profile
echo "worker-hive: agentihooks init with the bundle failed" >&2
