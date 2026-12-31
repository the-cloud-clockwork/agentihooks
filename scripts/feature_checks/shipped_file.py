"""Read a file of the repository no package ships, from the checkout the code runs from or from dev."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def text(path: str) -> str:
    """The text of the file at this path of the repository; CannotTell where neither place answers."""
    from scripts.feature_checks import pages_from_home

    file = ROOT / path
    if file.is_file():
        return file.read_text(encoding="utf-8")
    return pages_from_home.read(f"https://raw.githubusercontent.com/{pages_from_home.REPO}/dev/{path}")
