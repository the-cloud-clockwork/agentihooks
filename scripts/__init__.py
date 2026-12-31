import os
import sys

from scripts import gh_config

if sys.platform == "linux":
    try:
        from agentihooks_environment import clean_environment
    except ModuleNotFoundError as error:
        if error.name != "agentihooks_environment":
            raise
    else:
        os.environ.update(clean_environment(os.environ))
        os.environ.pop("WSL_INTEROP", None)
        os.environ.pop("WSLENV", None)
gh_config.pin(os.environ)
if os.environ.get("GITHUB_ACTIONS") != "true":
    from scripts import gh_audit

    gh_audit.install()
