"""Live check that a failed import check shows the error its command printed and its exit code, with no secret in it."""

from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.feature_checks import ledger_light_imports

CODE, ERROR = 7, "deliberate failure of a made up command"
SECRET = f"ghp_{'a' * 36}"
FAILS = f"import sys; print({SECRET!r}, file=sys.stderr); print({ERROR!r}, file=sys.stderr); sys.exit({CODE})"


def shown() -> bool:
    with TemporaryDirectory() as home:
        try:
            ledger_light_imports.fresh(Path(home), FAILS)
        except AssertionError as error:
            told = str(error)
            return ERROR in told and f"exited with {CODE}" in told and SECRET not in told
    return False
