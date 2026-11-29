from dataclasses import replace

from scripts.instruction_register.model import Candidate, Instruction, Outcome, Registration, Vector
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
        relevance_floor: float = 0.5,
    ) -> None:
        self.embedder = embedder
        self.reranker = reranker
        self.judge = judge
        self.store = store
        self.source = source
        self.candidate_limit = candidate_limit
        self.relevance_floor = relevance_floor

    def register(self, namespace: str, text: str, ref: str) -> Outcome:
        instruction = Instruction(ref, text)
        try:
            vector = self.embedder.embed(text)
        except Exception as error:
            return Outcome(instruction, reason=f"embed: {error}")
        try:
            saved = self.store.registration(namespace, ref)
        except Exception as error:
            return Outcome(instruction, reason=f"checkpoint: {error}")
        if saved is not None and saved.instruction == instruction:
            if saved.completed:
                return Outcome(instruction, stored=True, reason=saved.reason)
            return self._apply(namespace, saved, resuming=True)
        registration = self._select(namespace, instruction, vector)
        if registration.reason:
            return self._save(namespace, instruction, vector, (), registration.reason)
        try:
            self.store.checkpoint(namespace, registration)
        except Exception as error:
            return Outcome(instruction, reason=f"checkpoint: {error}")
        return self._apply(namespace, registration, resuming=False)

    def _select(self, namespace: str, instruction: Instruction, vector: Vector) -> Registration:
        try:
            candidates = tuple(
                candidate
                for candidate in self._candidates(namespace, instruction.text, vector, instruction.ref, 10)
                if candidate.score >= self.relevance_floor
            )
            marked = tuple(dict.fromkeys(self.judge.judge(instruction.text, candidates))) if candidates else ()
            candidates_by_ref = {candidate.instruction.ref: candidate.instruction for candidate in candidates}
            if not set(marked).issubset(candidates_by_ref):
                raise ValueError("judge returned refs outside its candidates")
        except Exception as error:
            return Registration(instruction, vector, (), reason=f"selection: {error}")
        return Registration(instruction, vector, tuple(candidates_by_ref[ref] for ref in marked))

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

    def _apply(self, namespace: str, registration: Registration, resuming: bool) -> Outcome:
        instruction = registration.instruction
        refs = tuple(judged.ref for judged in registration.superseded)
        present: set[str] | None = None
        if resuming:
            try:
                present = {item.ref for item in self.source.entries(namespace)}
            except Exception as error:
                return Outcome(instruction, pending=refs, reason=f"source read: {error}")
        removed: list[str] = []
        for index, judged in enumerate(registration.superseded):
            ref = judged.ref
            if present is None or ref in present:
                try:
                    if not self.source.remove(namespace, judged):
                        continue
                except Exception as error:
                    return Outcome(
                        instruction, tuple(removed), refs[index:], reason=f"source {ref}: {error}; removal unconfirmed"
                    )
            removed.append(ref)
            try:
                self.store.delete(namespace, ref)
            except Exception as error:
                return Outcome(instruction, tuple(removed), refs[index + 1 :], reason=f"vector {ref}: {error}")
        outcome = self._save(namespace, instruction, registration.vector, tuple(removed), registration.reason)
        if not outcome.stored:
            return outcome
        try:
            self.store.checkpoint(namespace, replace(registration, completed=True))
        except Exception as error:
            return replace(outcome, reason=f"{outcome.reason}; checkpoint: {error}".lstrip("; "))
        return outcome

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
