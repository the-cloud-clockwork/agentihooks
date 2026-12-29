from __future__ import annotations

import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from scripts.feature_checks.mcp_template_resources import run

CLEAN = "from fastmcp import FastMCP\nmcp = FastMCP('probe', on_duplicate='error', mask_error_details=True)\n@mcp.tool()\nasync def action() -> str:\n    return 'ok'\n"
FAULT = CLEAN.replace("async def", "def")


def probe(root: Path) -> bool:
    from scripts import fastmcp_lint

    source = root / "hooks" / "mcp" / "probe.py"
    source.parent.mkdir(parents=True)
    source.write_text(CLEAN)
    with redirect_stdout(StringIO()) as output:
        clean = fastmcp_lint.main(["--root", str(root)])
        source.write_text(FAULT)
        planted = fastmcp_lint.main(["--root", str(root)])
    if clean != 0 or planted != 1:
        print(output.getvalue(), file=sys.stderr)
    return clean == 0 and planted == 1


def read() -> bool:
    return run(__name__)


if __name__ == "__main__":
    sys.exit(0 if probe(Path(sys.argv[1])) else 1)
