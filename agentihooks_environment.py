import sys
from collections.abc import Mapping
from pathlib import PurePosixPath


def windows_drive(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return (
        len(parts) >= 3
        and parts[:2] == ("/", "mnt")
        and len(parts[2]) == 1
        and parts[2].isascii()
        and parts[2].isalpha()
    )


def clean_environment(environ: Mapping[str, str]) -> dict[str, str]:
    result = dict(environ)
    if sys.platform != "linux":
        return result
    if "PATH" in result:
        result["PATH"] = ":".join(folder for folder in result["PATH"].split(":") if not windows_drive(folder))
    result.pop("WSL_INTEROP", None)
    result.pop("WSLENV", None)
    return result
