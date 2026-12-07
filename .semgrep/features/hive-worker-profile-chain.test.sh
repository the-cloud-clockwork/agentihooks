#!/usr/bin/env bash
set -euo pipefail

# ruleid: feature-hive-worker-profile-chain
agentihooks init --bundle "$bundle_dir"
# ruleid: feature-hive-worker-profile-chain
"${install_env[@]}" agentihooks init
# ok: feature-hive-worker-profile-chain
"${install_env[@]}" agentihooks init --bundle "$bundle_dir" --profile "$worker_profile"
# ok: feature-hive-worker-profile-chain
"${install_env[@]}" agentihooks init --profile "$worker_profile"
# ok: feature-hive-worker-profile-chain
echo "worker-hive: agentihooks init with the bundle failed; init runs on the package roles alone" >&2
# ok: feature-hive-worker-profile-chain
printf '%s\n' "worker-hive: agentihooks init failed" >&2
