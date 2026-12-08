import re

KEY_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
KEY_STATEMENT = re.compile(r"^[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*=[ \t]*(?:\"(?:\\.|[^\"\\])*\"|[^\n]*)", re.MULTILINE)


def keys_per_line(blob: str) -> list[str]:
    names = []
    for line in blob.splitlines():
        # ruleid: dotenv-keys-per-physical-line
        m = KEY_LINE.match(line)
        if m:
            names.append(m.group(1))
    return names


def keys_per_statement(blob: str) -> list[str]:
    # ok: dotenv-keys-per-physical-line
    return [m.group(1) for m in KEY_STATEMENT.finditer(blob)]


def headers_per_line(blob: str) -> list[str]:
    header = re.compile(r"^([A-Za-z-]+):")
    names = []
    for line in blob.splitlines():
        # ok: dotenv-keys-per-physical-line
        m = header.match(line)
        if m:
            names.append(m.group(1))
    return names
