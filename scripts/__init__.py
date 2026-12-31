import os
import sys
from importlib.util import find_spec

from scripts import gh_config

if sys.platform == "linux" and find_spec("agentihooks_environment") is not None:
    from agentihooks_environment import clean_environment

    os.environ.update(clean_environment(os.environ))
    os.environ.pop("WSL_INTEROP", None)
    os.environ.pop("WSLENV", None)
gh_config.pin(os.environ)
if os.environ.get("GITHUB_ACTIONS") != "true":
    from scripts import gh_audit

    gh_audit.install()
