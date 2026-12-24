import base64
import os
import re
import subprocess

from scripts.ci_lab.checks import Token

GITHUB = "https://github.com/"
ERROR_CHARS = 600
CREDENTIAL = re.compile(r"(?<=://)[^/@\s]+@")


def failure(error: BaseException) -> str:
    """Return an expansion failure as text: a failed git command adds its error output collapsed to one line and cut
    to `ERROR_CHARS`, and any credential in a URL of the command or its output is masked, before that cut too."""
    if not isinstance(error, subprocess.CalledProcessError):
        return str(error)
    output = error.stderr.decode(errors="replace") if isinstance(error.stderr, bytes) else error.stderr or ""
    tail = CREDENTIAL.sub("***@", " ".join(output.split()))[:ERROR_CHARS]
    return CREDENTIAL.sub("***@", f"{error}: {tail}" if tail else str(error))


def environ(auth: Token) -> dict[str, str]:
    secret = base64.b64encode(f"x-access-token:{auth.get_token()}".encode()).decode()
    return {
        **os.environ,
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"http.{GITHUB}.extraheader",
        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {secret}",
        "GIT_TERMINAL_PROMPT": "0",
    }
