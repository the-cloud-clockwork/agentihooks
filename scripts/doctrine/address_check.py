import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.doctrine import cli
from scripts.profiles import doctrine


def holds() -> bool:
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        docs = root / doctrine.DIR / "docs"
        docs.mkdir(parents=True)
        texts = {
            "CI-MANIFESTO#4.1": "## 4.1 Delivery\nDELIVERY\n",
            "rule/security": "# Security\nSECURITY\n",
        }
        rows = list[dict[str, str]]()
        for position, (name, text) in enumerate(texts.items()):
            file = docs / f"{position:03d}.md"
            file.write_text(text)
            rows.append(
                {
                    "id": name,
                    "group": name.partition("#")[0],
                    "description": name,
                    "place": "demand",
                    "file": str(file.relative_to(root)),
                }
            )
        (root / doctrine.DIR / doctrine.INDEX).write_text(
            json.dumps({"home": str(root), "aliases": {"ci": "CI-MANIFESTO"}, "docs": rows})
        )
        for address, name in (
            ("doctrine://ci/4.1", "CI-MANIFESTO#4.1"),
            ("doctrine://manifesto/ci", "CI-MANIFESTO#4.1"),
            ("doctrine://docs/CI-MANIFESTO%234.1", "CI-MANIFESTO#4.1"),
            ("doctrine://rule/security", "rule/security"),
        ):
            output, error = StringIO(), StringIO()
            with redirect_stdout(output), redirect_stderr(error):
                code = cli.main(["read", address, "--home", str(root)])
            if code != 0 or output.getvalue() != texts[name]:
                return False
        return True
