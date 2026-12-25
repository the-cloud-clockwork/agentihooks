from typing import Any

from scripts.swarm import fencing


def externalize(store: Any, slug: str) -> None:
    """Give the stored document an external archive, as a document moved out of the inline layout has."""

    def move(doc: dict[str, Any]) -> None:
        fencing.hydrate_archive(store, doc)
        doc.setdefault("archive_ref", "")
        fencing._externalize_archive(store, slug, doc)

    fencing.write(store, slug, move)
