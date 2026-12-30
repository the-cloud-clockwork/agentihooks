#!/usr/bin/env bash
set -euo pipefail

# ruleid: worker-start-waits-to-register
agentihooks hive set "${start_flags[@]}" --reason "the worker started" "$member" "${set_args[@]}"
# ok: worker-start-waits-to-register
agentihooks hive set --wait "${start_flags[@]}" --reason "the worker started" "$member" "${set_args[@]}"
# ruleid: worker-start-waits-to-register
agentihooks hive set --reason "the chart sets the agent cap" "$member" "${cap_args[@]}"
# ok: worker-start-waits-to-register
agentihooks hive set --reason "the chart sets the agent cap" --wait "$member" "${cap_args[@]}"
# ruleid: worker-start-waits-to-register
agentihooks hive set "${start_flags[@]}" --reason "the worker started" \
  --wait "$member" "${set_args[@]}"
# ok: worker-start-waits-to-register
echo "worker-hive: agentihooks hive set did not reach the records" >&2
