"""Live check that section 13 of the installed FastMCP manifesto names the connector contract this install runs."""

from pathlib import Path

from hooks.connectors import contract, discovery
from hooks.doctrine import slicer


def read(package: Path | None = None) -> bool:
    """Whether the section the doctrine of the package registers for connectors has a body that names the protocol, its
    module and the entry point group under the names the installed code has."""
    from scripts.profiles import sidecar

    root = package or sidecar.PACKAGE
    found = sidecar.load(root, sidecar.registered([root]))
    if found is None or "fastmcp.13" not in found.sections:
        return False
    body = slicer.slice(found.documents["fastmcp"].read_text(), "13").partition("\n")[2]
    return all(f"`{name}`" in body for name in (contract.Connector.__name__, contract.__name__, discovery.GROUP))
