"""A fixture project whose in tree build backend writes an editable wheel with no build requirements, and a stale
regular install of an older version of the same project written by hand into a venv."""

import os
from pathlib import Path

NAME = "ci-lab-head"
VERSION = "2.0"
SCRIPT = "ci-lab-head"
STALE = "ci_lab_head-1.0.dist-info"
INFO = ("METADATA", "INSTALLER", "RECORD")
PROJECT = f"""[build-system]
requires = []
build-backend = "backend"
backend-path = ["."]

[project]
name = "{NAME}"
version = "{VERSION}"
"""
BACKEND = """import base64
import hashlib
import os
import zipfile

INFO = "ci_lab_head-2.0.dist-info"
WHEEL = "ci_lab_head-2.0-py3-none-any.whl"


def _hash(data):
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    files = {
        "ci_lab_head.pth": os.getcwd() + "\\n",
        INFO + "/METADATA": "Metadata-Version: 2.1\\nName: ci-lab-head\\nVersion: 2.0\\n",
        INFO + "/WHEEL": "Wheel-Version: 1.0\\nGenerator: ci-lab\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n",
        INFO + "/entry_points.txt": "[console_scripts]\\nci-lab-head = ci_lab_head:main\\n",
    }
    rows = [f"{path},{_hash(text.encode())},{len(text.encode())}" for path, text in files.items()]
    files[INFO + "/RECORD"] = "\\n".join([*rows, INFO + "/RECORD,,"]) + "\\n"
    with zipfile.ZipFile(os.path.join(wheel_directory, WHEEL), "w") as archive:
        for path, text in files.items():
            archive.writestr(path, text)
    return WHEEL
"""
MODULE = 'def main():\n    print("head")\n'


def head(tree: Path) -> Path:
    """Write the head project at tree: its pyproject, its in tree backend and its module, and return tree."""
    tree.mkdir(parents=True, exist_ok=True)
    (tree / "pyproject.toml").write_text(PROJECT)
    (tree / "backend.py").write_text(BACKEND)
    (tree / "ci_lab_head.py").write_text(MODULE)
    return tree


def purelib(venv: Path) -> Path:
    """Return venv's site packages folder."""
    (found,) = venv.glob("lib/python*/site-packages")
    return found


def stale(venv: Path) -> Path:
    """Install version 1.0 of the project into venv by hand, with a module the head lacks, a console script and a
    record row for a file that is gone, and return its dist-info folder."""
    site = purelib(venv)
    (site / "ci_lab_head.py").write_text('def main():\n    print("stale")\n')
    (site / "ci_lab_stale_only.py").write_text("")
    script = venv / "bin" / SCRIPT
    script.write_text(f"#!{venv / 'bin' / 'python'}\nfrom ci_lab_head import main\nmain()\n")
    script.chmod(0o755)
    info = site / STALE
    info.mkdir()
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {NAME}\nVersion: 1.0\n")
    (info / "INSTALLER").write_text("pip\n")
    rows = ("ci_lab_head.py", "ci_lab_stale_only.py", "ci_lab_gone.py", *(f"{STALE}/{name}" for name in INFO))
    bin_row = os.path.relpath(script, site)
    (info / "RECORD").write_text("".join(f"{row},,\n" for row in (*rows, bin_row)))
    return info


def listing(venv: Path) -> dict[str, list[str]]:
    """Return the sorted entry names of venv's site packages and bin folders."""
    return {
        name: sorted(path.name for path in folder.iterdir())
        for name, folder in (("site", purelib(venv)), ("bin", venv / "bin"))
    }
