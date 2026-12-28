from __future__ import annotations

import re

from hooks.doctrine.schema import DoctrineError


class Ambiguous(DoctrineError):
    pass


def resolve(citation: str) -> str:
    wanted = citation.strip()
    if re.fullmatch(r"§\s*\d+(?:\.\d+)*", wanted):
        raise Ambiguous(f"ambiguous citation {citation}; name the document")
    match = re.fullmatch(r"(.+?)\s*§\s*(\d+(?:\.\d+)*)", wanted)
    if match:
        title = re.sub(r"\bmanifesto\b", "", match[1], flags=re.I).strip()
        stem = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
        return f"{stem}.{match[2]}"
    if re.fullmatch(r"[a-z][a-z0-9-]*\.\d+(?:\.\d+)*", wanted):
        return wanted
    raise DoctrineError(f"unknown doctrine citation {citation}")
