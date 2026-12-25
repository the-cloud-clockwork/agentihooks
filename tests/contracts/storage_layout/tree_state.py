from pathlib import Path


def stamped(root: Path) -> dict[str, tuple[int, int, bytes | None]]:
    """Return each path below root with its mode, change time and bytes, so two calls compare a whole tree."""
    return {
        str(p.relative_to(root)): (p.lstat().st_mode, p.lstat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
        for p in sorted(root.rglob("*"))
    }
