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
