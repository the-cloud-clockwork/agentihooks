from pathlib import Path
from tempfile import TemporaryDirectory

from hooks.doctrine import loader
from hooks.doctrine.layers import Layer


def read() -> bool:
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        layers = [Layer(name, root / name) for name in ("package", "bundle")]
        for layer, digest in zip(layers, ("earlier", "later"), strict=True):
            layer.root.mkdir()
            (layer.root / "doctrine.yaml").write_text(
                f"version: 1\nsections:\n  - id: ci.3.1\n    disclosure: trigger\n    digest: {digest}\n"
            )
        winner = loader.load(layers).sections.get("ci.3.1")
        return (
            winner is not None
            and winner.digest == "later"
            and winner.layer == layers[1].name
            and winner.layer_rank == 1
        )
