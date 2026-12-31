"""Live check that the start of the swarm node image becomes its supervisor, so the supervisor is process one and gets
the stop signal itself. The start script is read and never run."""

SCRIPT = "docker/swarm-node/entrypoint.sh"
BRANCH = '== python && "${2:-}" == /opt/swarm-node/supervisor.py ]]; then\n'


def replaced() -> bool:
    """Whether the supervisor's branch of the start script ends by becoming the supervisor and never starts it beside
    itself."""
    from scripts.feature_checks import shipped_file

    lines = shipped_file.text(SCRIPT).partition(BRANCH)[2].partition("\nfi\n")[0].split("\n")
    return lines[-1].strip() == 'exec "$@"' and '"$@" &' not in [line.strip() for line in lines]
