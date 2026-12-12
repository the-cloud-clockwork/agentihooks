#!/usr/bin/env bash
set -euo pipefail

python3 - <<'PY'
import re
# ruleid: feature-hive-container-env-mcp-keys
keep = re.compile(r'^(AH_|AGENTIHOOKS_|HIVE_|SWARM_|LANGFUSE_|BRAIN_|AMYGDALA_|KB_ROUTER_TOKEN|SSL_CERT_FILE)')
# ok: feature-hive-container-env-mcp-keys
keep = re.compile(r'^(AH_|AGENTIHOOKS_|HIVE_|SWARM_|LANGFUSE_|BRAIN_|AMYGDALA_|MCP_KEY_|KB_ROUTER_TOKEN|SSL_CERT_FILE)')
PY
