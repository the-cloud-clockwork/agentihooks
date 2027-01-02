"""Live check that the first refresh of a knowledge index embeds and stores a bounded number of chunks at a time."""

from pathlib import Path
from tempfile import TemporaryDirectory

LIMIT = 1024


def bounded() -> bool:
    """Whether a first refresh of more chunks than the limit never embeds more than it at once, stores them all and
    names each as added."""
    from scripts.ledger_knowledge.chunks import Chunk
    from scripts.ledger_knowledge.index import HashEmbedder, KnowledgeIndex, Refresh

    sizes: list[int] = []

    class Sized(HashEmbedder):
        def embed(self, texts: list[str]) -> list[list[float]]:
            sizes.append(len(texts))
            return super().embed(texts)

    chunks = [Chunk(f"n{at}#0", f"n{at}", "", "note", "n", f"word{at}") for at in range(LIMIT + 1)]
    with TemporaryDirectory() as folder:
        index = KnowledgeIndex(Path(folder) / "k.sqlite3", Sized(4))
        found = index.refresh(chunks, 1)
        return max(sizes) <= LIMIT and found == Refresh(added=len(chunks)) and index.counts() == {"note": len(chunks)}
