from scripts.instruction_register.model import Candidate, Instruction, Outcome, Vector
from scripts.instruction_register.ports import Embedder, Judge, Reranker, Source, VectorStore


class Register:
    def __init__(
        self,
        embedder: Embedder,
        reranker: Reranker,
        judge: Judge,
        store: VectorStore,
        source: Source,
        candidate_limit: int = 50,
    ) -> None:
        self.embedder = embedder
        self.reranker = reranker
        self.judge = judge
        self.store = store
        self.source = source
        self.candidate_limit = candidate_limit

    def register(self, namespace: str, text: str, ref: str) -> Outcome:
        instruction = Instruction(ref, text)
        try:
            vector = self.embedder.embed(text)
        except Exception as error:
            return Outcome(instruction, reason=f"embed: {error}")
        try:
            candidates = self._candidates(namespace, text, vector, ref, 10)
            marked = tuple(dict.fromkeys(self.judge.judge(text, candidates))) if candidates else ()
            known = {candidate.instruction.ref for candidate in candidates}
            if not set(marked).issubset(known):
                raise ValueError("judge returned refs outside its candidates")
        except Exception as error:
            return self._save(namespace, instruction, vector, (), f"selection: {error}")
        return self._apply(namespace, instruction, vector, marked)

    def _candidates(
        self, namespace: str, text: str, vector: Vector, exclude: str | None, k: int
    ) -> tuple[Candidate, ...]:
        found = self.store.nearest(namespace, vector, max(self.candidate_limit, k))
        candidates = tuple(candidate for candidate in found if candidate.instruction.ref != exclude)
        if not candidates:
            return ()
        ranked = tuple(self.reranker.rerank(text, candidates, k))[:k]
        known = {candidate.instruction.ref for candidate in candidates}
        if any(candidate.instruction.ref not in known for candidate in ranked):
            raise ValueError("reranker returned refs outside its candidates")
        return ranked

    def _apply(self, namespace: str, instruction: Instruction, vector: Vector, refs: tuple[str, ...]) -> Outcome:
        removed: list[str] = []
        for index, ref in enumerate(refs):
            try:
                self.source.remove(namespace, ref)
            except Exception as error:
                return Outcome(instruction, tuple(removed), refs[index:], reason=f"source {ref}: {error}")
            removed.append(ref)
            try:
                self.store.delete(namespace, ref)
            except Exception as error:
                return Outcome(instruction, tuple(removed), refs[index + 1 :], reason=f"vector {ref}: {error}")
        return self._save(namespace, instruction, vector, tuple(removed), "")

    def _save(
        self, namespace: str, instruction: Instruction, vector: Vector, removed: tuple[str, ...], reason: str
    ) -> Outcome:
        try:
            self.store.put(namespace, instruction, vector)
        except Exception as error:
            return Outcome(instruction, removed, reason=f"{reason}; store: {error}".lstrip("; "))
        return Outcome(instruction, removed, stored=True, reason=reason)

    def search(self, namespace: str, text: str, k: int = 10) -> tuple[Candidate, ...]:
        if k <= 0:
            return ()
        return self._candidates(namespace, text, self.embedder.embed(text), None, k)

    def reindex(self, namespace: str) -> tuple[Outcome, ...]:
        outcomes: list[Outcome] = []
        for instruction in self.source.entries(namespace):
            try:
                vector = self.embedder.embed(instruction.text)
            except Exception as error:
                outcomes.append(Outcome(instruction, reason=f"embed: {error}"))
            else:
                outcomes.append(self._save(namespace, instruction, vector, (), ""))
        return tuple(outcomes)
