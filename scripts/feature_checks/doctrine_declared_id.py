from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory

from hooks.doctrine.schema import DoctrineError
from scripts.profiles import doctrine

STEM = "DEVELOPMENT-MANIFESTO"
SECTION = f"{STEM}#4.1"


def _sections(root: Path, received: Sequence[Path], section_id: str) -> list[str] | None:
    """The sections a home keeps of a bundle entry named ``section_id``, or None when the render refuses the entry."""
    package, bundle = root / "package", root / "bundle"
    (bundle / "doctrine.yaml").write_text(f"version: 1\nsections:\n  {section_id}:\n    digest: Land on dev.\n")
    layers = doctrine.Layers({}, [], {}, received, {}, [], [package, bundle])
    try:
        merged = doctrine.plan(doctrine.Disclosure((), ()), layers, root / "home").sidecars
    except DoctrineError as exc:
        if f"unknown doctrine id {section_id}" in str(exc):
            return None
        raise
    return list(merged.sections) if merged else []


def read() -> bool:
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        manifesto = root / "package" / "manifestos" / f"{STEM}.md"
        manifesto.parent.mkdir(parents=True)
        (root / "bundle").mkdir()
        manifesto.write_text("# Development Manifesto\n\n## 4. The Cycle\n\n### 4.1 Direct Work\n\nWork.\n")
        (root / "package" / "doctrine.yaml").write_text(
            f"version: 1\ndocuments:\n  dev:\n    path: manifestos/{STEM}.md\n"
        )
        return (
            _sections(root, [manifesto], "dev.4.1") == [SECTION]
            and _sections(root, [], "dev.4.1") == []
            and _sections(root, [manifesto], "dev.9") is None
            and _sections(root, [], "dev.9") is None
        )
