from __future__ import annotations

import re

from hooks.doctrine.schema import Doctrine, DoctrineError, Document

DEFAULT_DOCUMENTS = (
    Document("ci", cite="CI Manifesto"),
    Document("dev", cite="Development Manifesto"),
    Document("delivery", cite="Delivery Requirements"),
)


class Ambiguous(DoctrineError):
    pass


def resolve(citation: str, doctrine: Doctrine | None = None) -> str:
    wanted = citation.strip()
    title, mark, number = wanted.rpartition("§")
    if mark and re.fullmatch(r"\d+(?:\.\d+)*", number := number.strip()):
        if not title.strip():
            raise Ambiguous(f"ambiguous citation {citation}; name the document")
        documents = doctrine.documents.values() if doctrine is not None else DEFAULT_DOCUMENTS
        alias = " ".join(title.casefold().split())
        found = sorted(
            {
                document.id
                for document in documents
                if alias
                in {" ".join(name.casefold().split()) for name in (document.cite, document.title, document.id) if name}
            }
        )
        if len(found) > 1:
            raise Ambiguous(f"ambiguous citation {citation}: {', '.join(found)}")
        if found:
            return f"{found[0]}.{number}"
        if doctrine is not None:
            raise DoctrineError(f"unknown doctrine citation {citation}")
        title = re.sub(r"\bmanifesto\b", "", title, flags=re.I).strip()
        stem = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
        return f"{stem}.{number}"
    if re.fullmatch(r"[a-z][a-z0-9-]*\.\d+(?:\.\d+)*", wanted):
        return wanted
    raise DoctrineError(f"unknown doctrine citation {citation}")
