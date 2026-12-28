"""Which ledger a session of a proof swarm works on: the ledger folder its launcher named, or, for a proof that says so,
the live ledger that every other session uses."""

import shlex
from collections.abc import Mapping
from pathlib import Path

SETTING = "AGENTIHOOKS_PROOF_LEDGER"
CALLER = "AGENTIHOOKS_PROOF_CALLER_SWARM"
OWN, SERVED = "own", "served"
SERVED_KEY = "served-ledger"
FOLDER, DEPLOYMENT = "LEDGER_DIR", "AGENTIHOOKS_DEPLOYMENT"
KEPT = (FOLDER, "LEDGER_PORT", "LEDGER_HOST")
NAMES = frozenset(
    {
        SETTING,
        CALLER,
        *KEPT,
        DEPLOYMENT,
        "AGENTIHOOKS_HOSTED_LEDGER_URL",
        "AGENTIHOOKS_SCRATCH_SHARED_DATABASE",
        "AGENTIHOOKS_SWARM_DATABASE_URL",
        "LEDGER_API_HOST",
        "LEDGER_API_PORT",
        "LEDGER_READ_PORT",
        "LEDGER_URL",
        "SWARM_ADOPT_LEDGER_DIR",
        "SWARM_URL",
    }
)


def _says(environ: Mapping[str, str], value: str) -> bool:
    if environ.get(SETTING) != value:
        return False
    from scripts.swarm.naming import PROOF_RE

    return PROOF_RE.fullmatch(environ.get("AGENTIHOOKS_SWARM", "")) is not None


def own(environ: Mapping[str, str]) -> bool:
    """Whether this process belongs to a proof session that works on the proof's own ledger folder."""
    return _says(environ, OWN)


def chosen(environ: Mapping[str, str], files: Mapping[str, str]) -> dict[str, str]:
    """The environment of a proof swarm's session with the ledger it works on; ``files`` holds what the env files set.
    A proof that names no folder of its own is refused, unless its setting says it works on the live ledger."""
    if _says(environ, SERVED):
        return dict(environ)
    named = environ.get(FOLDER, "")
    folder = Path(named).expanduser().absolute()
    home = Path(environ.get("HOME") or Path.home())
    live = {home / "development-ledger", Path(files.get(FOLDER) or home / "development-ledger").expanduser()}
    if not named or folder.resolve() in {path.resolve() for path in live}:
        raise ValueError(
            f"proof swarm {environ.get('AGENTIHOOKS_SWARM')} names no ledger of its own, and a proof never opens the "
            f"live one by accident; set {FOLDER} to a folder of the proof, or {SETTING}={SERVED} for a proof that works "
            "on the live ledger on purpose"
        )
    return {
        **{name: value for name, value in environ.items() if name not in NAMES},
        **{name: environ[name] for name in KEPT if environ.get(name)},
        FOLDER: str(folder),
        DEPLOYMENT: "local",
        SETTING: OWN,
    }


def launcher_lines(environ: Mapping[str, str]) -> str:
    """The shell lines that give a proof session its ledger after the env files ran; none for any other session."""
    if _says(environ, SERVED):
        return f"export {SETTING}={SERVED}\n"
    if not own(environ):
        return ""
    held = [name for name in sorted(NAMES) if name in environ]
    return f"unset {' '.join(sorted(NAMES))}\n" + "".join(f"export {n}={shlex.quote(environ[n])}\n" for n in held)
