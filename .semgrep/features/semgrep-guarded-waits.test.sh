#!/usr/bin/env bash
set -euo pipefail

# ruleid: feature-semgrep-guarded-waits
wait "$pid" || true
# ruleid: feature-semgrep-guarded-waits
wait "$pid" || :
# ok: feature-semgrep-guarded-waits
wait "$pid" || status=1
