from dataclasses import replace
from math import inf

from scripts.instruction_register.model import Candidate, Instruction, Outcome, Registration, Vector
from scripts.instruction_register.ports import Embedder, EmbeddingRefusal, Judge, Reranker, Source, VectorStore
from scripts.instruction_register.vectors import SIMILARITY_FLOOR


class Register:
    candidate_limit = 50

    def __init__(
        self,
        embedder: Embedder,
        reranker: Reranker,
        judge: Judge,
        store: VectorStore,
        source: Source,
        relevance_floor: float = 0.5,
        similarity_floor: float = SIMILARITY_FLOOR,
    ) -> None:
        self.embedder = embedder
        self.reranker = reranker
        self.judge = judge
        self.store = store
        self.source = source
        self.relevance_floor = relevance_floor
        self.similarity_floor = similarity_floor

    def register(self, namespace: str, text: str, ref: str) -> Outcome:
        instruction = Instruction(ref, text)
        try:
            saved = self.store.registration(namespace, ref)
        except Exception as error:
            return Outcome(instruction, reason=f"checkpoint: {error}", failed_stages=("checkpoint",))
        if saved is not None and saved.instruction == instruction:
            if saved.completed:
                return Outcome(instruction, stored=True, reason=saved.reason, failed_stages=saved.failed_stages)
            return self._apply(namespace, saved, resuming=True)
        try:
            vector = self.embedder.embed(text)
        except Exception as error:
            return Outcome(instruction, reason=f"embed: {error}", failed_stages=("embed",))
        registration = self._select(namespace, instruction, vector)
        if registration.reason:
            if saved is not None:
                try:
                    self.store.delete(namespace, ref)
                except Exception as error:
                    return Outcome(instruction, reason=f"checkpoint: {error}", failed_stages=("checkpoint",))
            return self._save(namespace, instruction, vector, (), registration.reason, registration.failed_stages)
        try:
            self.store.checkpoint(namespace, registration)
        except Exception as error:
            return Outcome(instruction, reason=f"checkpoint: {error}", failed_stages=("checkpoint",))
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
            return Registration(instruction, vector, (), reason=f"selection: {error}", failed_stages=("selection",))
        return Registration(instruction, vector, tuple(candidates_by_ref[ref] for ref in marked))

    def _candidates(
        self, namespace: str, text: str, vector: Vector, exclude: str | None, k: int
    ) -> tuple[Candidate, ...]:
        return self._ranked(namespace, text, vector, exclude, k, self.similarity_floor)

    def _ranked(
        self, namespace: str, text: str, vector: Vector, exclude: str | None, k: int, floor: float
    ) -> tuple[Candidate, ...]:
        """The reranked stored instructions whose own cosine to the vector meets the floor."""
        found = self.store.nearest(namespace, vector, max(self.candidate_limit, k))
        candidates = tuple(
            candidate for candidate in found if candidate.instruction.ref != exclude and candidate.score >= floor
        )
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
                return Outcome(instruction, pending=refs, reason=f"source read: {error}", failed_stages=("source",))
        removed: list[str] = []
        kept: list[Instruction] = []
        for index, judged in enumerate(registration.superseded):
            ref = judged.ref
            if present is None or ref in present:
                try:
                    answer: object = self.source.remove(namespace, judged)
                    if answer is False:
                        kept.append(judged)
                        continue
                    if answer is not True:
                        raise TypeError(f"removal answered {answer!r}, not True or False")
                except Exception as error:
                    reason = f"source {ref}: {error}; removal unconfirmed"
                    return Outcome(
                        instruction,
                        tuple(removed),
                        refs[index:],
                        reason=reason,
                        kept=tuple(kept),
                        failed_stages=("source",),
                    )
            removed.append(ref)
            try:
                self.store.delete(namespace, ref)
            except Exception as error:
                reason = f"vector {ref}: {error}"
                return Outcome(
                    instruction,
                    tuple(removed),
                    refs[index + 1 :],
                    reason=reason,
                    kept=tuple(kept),
                    failed_stages=("vector",),
                )
        outcome = self._save(
            namespace, instruction, registration.vector, tuple(removed), registration.reason, registration.failed_stages
        )
        outcome = replace(outcome, kept=tuple(kept))
        if not outcome.stored:
            return outcome
        try:
            self.store.checkpoint(namespace, replace(registration, completed=True))
        except Exception as error:
            return replace(
                outcome,
                reason=f"{outcome.reason}; checkpoint: {error}".lstrip("; "),
                failed_stages=(*outcome.failed_stages, "checkpoint"),
            )
        return outcome

    def _save(
        self,
        namespace: str,
        instruction: Instruction,
        vector: Vector,
        removed: tuple[str, ...],
        reason: str,
        failed_stages: tuple[str, ...] = (),
    ) -> Outcome:
        try:
            self.store.put(namespace, instruction, vector)
        except Exception as error:
            return Outcome(
                instruction,
                removed,
                reason=f"{reason}; store: {error}".lstrip("; "),
                failed_stages=(*failed_stages, "store"),
            )
        return Outcome(instruction, removed, stored=True, reason=reason, failed_stages=failed_stages)

    def search(self, namespace: str, text: str, k: int = 10) -> tuple[Candidate, ...]:
        if k <= 0:
            return ()
        return self._ranked(namespace, text, self.embedder.embed(text), None, k, -inf)

    def reindex(self, namespace: str) -> tuple[Outcome, ...]:
        indexed = tuple(self.store.references(namespace))
        entries = tuple(self.source.entries(namespace))
        current = {instruction.ref for instruction in entries}
        for ref in indexed:
            if ref not in current:
                self.store.delete(namespace, ref)
        outcomes: list[Outcome] = []
        for instruction in entries:
            try:
                vector = self.embedder.embed(instruction.text)
            except Exception as error:
                outcomes.append(Outcome(instruction, reason=f"embed: {error}", failed_stages=("embed",)))
            else:
                outcomes.append(self._reindexed(namespace, instruction, vector))
        return tuple(outcomes)

    def _reindexed(self, namespace: str, instruction: Instruction, vector: Vector) -> Outcome:
        try:
            saved = self.store.registration(namespace, instruction.ref)
            if saved is not None and saved.instruction != instruction:
                self.store.delete(namespace, instruction.ref)
            elif saved is not None and not saved.completed:
                self.store.checkpoint(namespace, replace(saved, vector=vector))
        except Exception as error:
            return Outcome(instruction, reason=f"checkpoint: {error}", failed_stages=("checkpoint",))
        return self._save(namespace, instruction, vector, (), "")


class FailFastEmbedder:
    """Embedder that stops calling its gateway after the first failure other than a per line content refusal, so a
    gateway that hangs costs one request timeout per command instead of one per stored line."""

    def __init__(self, embedder: Embedder) -> None:
        self.embedder = embedder
        self.failure = ""

    def embed(self, text: str) -> Vector:
        if self.failure:
            raise ValueError(f"skipped after an earlier embedding failure: {self.failure}")
        try:
            return self.embedder.embed(text)
        except EmbeddingRefusal:
            raise
        except Exception as error:
            self.failure = str(error) or type(error).__name__
            raise
