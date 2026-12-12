from collections.abc import Iterator


def first_line_only(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    open_quote = ""
    for raw in text.splitlines():
        # ruleid: env-file-quoted-value-lines-skipped
        if open_quote:
            if open_quote in raw:
                open_quote = ""
            continue
        name, _, value = raw.partition("=")
        if value[:1] == '"' and value.find('"', 1) == -1:
            open_quote = '"'
        values[name] = value.strip('"')
    return values


def first_line_only_by_find(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    quote = ""
    for line in text.splitlines():
        # ruleid: env-file-quoted-value-lines-skipped
        if quote:
            if line.find(quote) != -1:
                quote = ""
            continue
        name, _, value = line.partition("=")
        values[name] = value
    return values


def joined(text: str) -> Iterator[str]:
    pending: list[str] = []
    quote = ""
    for raw in text.splitlines():
        # ok: env-file-quoted-value-lines-skipped
        if quote:
            pending.append(raw)
            if quote in raw:
                yield "\n".join(pending)
                pending, quote = [], ""
            continue
        yield raw
