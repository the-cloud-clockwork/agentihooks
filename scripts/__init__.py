import os
import sys

from scripts import gh_config

if sys.platform == "linux":
    from hooks.environment import clean

    os.environ.update(clean(os.environ))
gh_config.pin(os.environ)
if os.environ.get("GITHUB_ACTIONS") != "true":
    from scripts import gh_audit

    gh_audit.install()
