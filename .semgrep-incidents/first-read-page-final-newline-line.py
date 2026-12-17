from typing import Any


# ruleid: first-read-page-final-newline-line
def _file_page_bad(file: dict[str, Any], lines: list[str]) -> tuple[int, int] | None:
    first, count, text = file["startLine"], file["numLines"], file["content"]
    page = lines[first - 1 : first - 1 + count]
    if file["totalLines"] != len(lines) or len(page) != count or text.splitlines() != page:
        return None
    return first, first + count - 1


# ok: first-read-page-final-newline-line
def _file_page_good(file: dict[str, Any], content: str) -> tuple[int, int] | None:
    first, count, text = file["startLine"], file["numLines"], file["content"]
    lines = content.splitlines()
    closed = content.endswith("\n") and file["totalLines"] == len(lines) + 1
    counted, delivered = ([*lines, ""], text.split("\n")) if closed else (lines, text.splitlines())
    page = counted[first - 1 : first - 1 + count]
    if file["totalLines"] != len(counted) or len(page) != count or delivered != page:
        return None
    return first, first + count - 1
