"""The agentihooks console script."""

from scripts import install


def main() -> None:
    """Hand every command to the installer's command line."""
    install.main()


if __name__ == "__main__":
    main()
