import re
from pathlib import Path

from hooks.doctrine import layers, loader
from hooks.doctrine.schema import DoctrineError
from scripts.doctrine import compile as compiler
from scripts.profiles.compiled import start_text

PACKAGE = Path(__file__).resolve().parents[2] / "profiles" / "package"
HEADING = "# FastMCP — Four Components, One Way (HARD RULE)"
REMOVED = re.compile(
    r"(?<![A-Za-z0-9])(?:doctrine_(?:read|lookup|index|brief)|resource_(?:list|read)|prompt[_]get)(?![A-Za-z0-9_])"
    r"|\bagentihooks\s+doctrine\s+(?:read|index|lookup)\b"
)


def holds() -> bool:
    roles = sorted((PACKAGE / "roles").glob("*/CLAUDE.md"))
    if not roles:
        return False
    try:
        for source in [None, *roles]:
            roots = [layers.Layer("package", PACKAGE)]
            chain = []
            if source is not None:
                name = source.parent.name
                roots.append(layers.Layer(f"package:{name}", source.parent))
                chain = [(name, source)]
            doctrine = loader.load(roots)
            for harness in ("claude", "codex"):
                compiled = compiler.compile(doctrine, chain, harness, every_role=source is None)
                text = start_text(compiled, ("", ""))
                if text.splitlines().count(HEADING) != 1 or REMOVED.search(text):
                    return False
    except (DoctrineError, OSError):
        return False
    return True
