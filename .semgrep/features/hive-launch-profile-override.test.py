from collections.abc import Mapping


def shell_kept(environ: Mapping[str, str]) -> set[str]:
    from scripts.swarm.naming import PROOF_RE

    swarm = environ.get("AGENTIHOOKS_SWARM")
    # ruleid: feature-hive-launch-profile-override
    return ({"AGENTIHOOKS_SWARM_REDIS_URL"} & set(environ)) if swarm and PROOF_RE.fullmatch(swarm) else set()


def shell_kept(environ: Mapping[str, str]) -> set[str]:
    from scripts.swarm.naming import PROOF_RE

    swarm = environ.get("AGENTIHOOKS_SWARM")
    # ok: feature-hive-launch-profile-override
    return (({"AGENTIHOOKS_SWARM_REDIS_URL"} & set(environ)) if swarm and PROOF_RE.fullmatch(swarm) else set[str]()) | (
        {"AGENTIHOOKS_PROFILE"} & set(environ)
    )
