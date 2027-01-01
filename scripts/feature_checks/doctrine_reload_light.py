"""Live check that the older name of the doctrine reload runs the installed reload without loading the canary player or
the command that holds it. Nothing is rendered."""

import io
from argparse import Namespace
from contextlib import redirect_stdout
from unittest.mock import call, patch

from scripts.feature_checks import loaded_modules

LEFT_OUT = ("scripts.doctrine.canary", "scripts.doctrine.cli")


def light() -> bool:
    """Whether the command reaches the reload while neither module can be imported."""
    from scripts.doctrine import reload
    from scripts.targets import claude_target

    install = claude_target.installer()
    asked = Namespace(profile="probe", dry_run=True, clear=False)
    with (
        patch.object(reload, "reload", return_value=0) as reloaded,
        loaded_modules.lent(dict.fromkeys(LEFT_OUT)),
        redirect_stdout(io.StringIO()),
    ):
        try:
            install._cmd_refresh_rules(asked)
        except ImportError:
            return False
    return reloaded.call_args_list == [call(asked)]
