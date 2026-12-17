import json
from pathlib import Path


def hand_list(root: Path) -> list[Path]:
    # ruleid: feature-fleet-reinstall-sweep
    names = ["agentibrain-kernel", "agentihooks-bundle"]
    return [root / name for name in names]


def also_hand_listed(root: Path) -> list[Path]:
    # ruleid: feature-fleet-reinstall-sweep
    kernel = root / "agentibrain-kernel"
    return [kernel]


def compiled(manifest: Path) -> list[str]:
    # ok: feature-fleet-reinstall-sweep
    return [row["locator"]["repo"] for row in json.loads(manifest.read_text())]
