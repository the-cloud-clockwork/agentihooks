import os
import sys

from agentihooks_environment import clean_environment as clean_environment
from agentihooks_environment import windows_drive as windows_drive
from scripts import gh_config

if sys.platform == "linux":
    os.environ.update(clean_environment(os.environ))
    os.environ.pop("WSL_INTEROP", None)
    os.environ.pop("WSLENV", None)
gh_config.pin(os.environ)
if os.environ.get("GITHUB_ACTIONS") != "true":
    from scripts import gh_audit

    gh_audit.install()
