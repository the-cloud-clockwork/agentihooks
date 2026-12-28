from __future__ import annotations

import re

from hooks.doctrine.schema import DoctrineError


class Ambiguous(DoctrineError):
    pass


def resolve(citation: str) -> str:
    wanted = citation.strip()
    title, mark, number = wanted.rpartition("§")
    if mark and re.fullmatch(r"\d+(?:\.\d+)*", number := number.strip()):
        if not title.strip():
            raise Ambiguous(f"ambiguous citation {citation}; name the document")
        title = re.sub(r"\bmanifesto\b", "", title, flags=re.I).strip()
        stem = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
        return f"{stem}.{number}"
    if re.fullmatch(r"[a-z][a-z0-9-]*\.\d+(?:\.\d+)*", wanted):
        return wanted
    raise DoctrineError(f"unknown doctrine citation {citation}")
