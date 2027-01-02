from unittest.mock import patch

from hooks.context import plan_read_guard as guard

FOLDER = "/srv/planted-ledger"
PLAN = "a" * 64 + ".md"
ENVIRON = {"AGENTIHOOKS_SWARM": "planted", "AGENTIHOOKS_SWARM_LANE": "ci", "LEDGER_DIR": FOLDER}
TABLES = (
    "python3 - <<'PY'\nrow = '''pod-0 planted-ledger 425984 saved'''\nPY",
    "mkdir -p work; cat > table.tsv <<'E'\npod-0\tplanted-ledger\t425984\nE\ndate",
    "T=$(mktemp -d); cat > fix.py <<'E'\nU = 'http://127.0.0.1:8765/artifacts/demo/plan1.md'\nE\npython fix.py $T",
)
ARTIFACTS = (
    f"cat > {FOLDER}/planted.media/{PLAN} <<'E'\nrow\nE",
    f"python3 - <<'PY'\nopen('{FOLDER}/planted.media/{PLAN}', 'w')\nPY",
    "bash <<'E'\ngrep -rn needle planted-ledger\nE",
    "grep -rn needle planted-ledger",
)


def refused(command: str) -> bool:
    return guard.check({"tool_name": "Bash", "tool_input": {"command": command}}, ENVIRON) is not None


def _holds() -> bool:
    with patch.object(guard, "_plans", lambda _env, _slug: ({PLAN}, None)):
        return not any(map(refused, TABLES)) and all(map(refused, ARTIFACTS))


check = _holds
