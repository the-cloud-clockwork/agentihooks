"""The agentihooks console script."""

import sys
from importlib import import_module


def main() -> None:
    """Run a ledger command on its own code, after the settings files its modules read at import, and a solo link or
    init --here on its own; hand every other command to the installer's command line."""
    argv = sys.argv[1:]
    if argv[:1] in (["ledger"], ["api"]):
        import_module("hooks.config")
        from scripts.swarm_ledger import run

        raise SystemExit(run(argv[1:], prog=argv[0]))
    if argv[:1] in (["link-profile"], ["init"]):
        from scripts.profiles import solo

        if solo.takes(argv):
            raise SystemExit(solo.main(argv))
    from scripts import install

    install.main()


if __name__ == "__main__":
    main()
