from typing import Any


def unpaged(args: dict[str, Any], file: dict[str, Any]) -> bool:
    offset = args.get("offset", 1)
    # ruleid: first-read-single-unpaged-read
    if offset != 1:
        return False
    # ruleid: first-read-single-unpaged-read
    return file["startLine"] == 1


def paged(args: dict[str, Any], file: dict[str, Any]) -> bool:
    offset = args.get("offset", 1)
    # ok: first-read-single-unpaged-read
    return max(offset, 1) == file["startLine"] and file["numLines"] >= 1
