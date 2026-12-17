def _lines(text: str) -> list[str]:
    lines = text.replace("\r\n", "\n").split("\n")
    return lines[:-1] if lines[-1] == "" else lines


def _mark_read_bad(content: str) -> int:
    # ruleid: first-read-brief-lines-by-splitlines
    return len(content.splitlines())


def _mark_read_good(content: str) -> int:
    # ok: first-read-brief-lines-by-splitlines
    return len(_lines(content))
