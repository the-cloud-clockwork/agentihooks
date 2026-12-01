import json
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest

from scripts.instruction_register import gateway
from scripts.instruction_register.engine import Register
from scripts.instruction_register.fakes import MemoryEmbedder, MemorySource, MemoryVectorStore
from scripts.instruction_register.model import Candidate, Instruction, Outcome

type Answer = Callable[[list[str]], dict[str, Any]]

UNRELATED = Instruction("unrelated", "Name every scratch proof swarm from code, never by hand.")
ENGLISH = Instruction("english", "Write ledger chat in English only.")
SPANISH = Instruction("spanish", "Write ledger chat in Spanish only; this replaces the rule to write it in English.")
ORDERS = pytest.mark.parametrize(
    "order", [(UNRELATED, ENGLISH), (ENGLISH, UNRELATED)], ids=["unrelated-first", "related-first"]
)


def answering(monkeypatch: pytest.MonkeyPatch, rerank: Answer, judge: Answer) -> list[dict[str, Any]]:
    for suffix, value in {
        "URL": "http://litellm.anton-prod.svc:4000/v1",
        "KEY": "test-key",
        "RERANK_MODEL": "test-rerank",
        "JUDGE_MODEL": "test-judge",
    }.items():
        monkeypatch.setenv(f"AGENTIHOOKS_INSTRUCTION_REGISTER_{suffix}", value)
    requests: list[dict[str, Any]] = []

    def open_request(request: Any, timeout: int) -> MagicMock:
        payload = json.loads(request.data)
        data = json.loads(payload["messages"][1]["content"])
        requests.append(payload | {"data": data})
        texts = [row["text"] for row in data["candidates"]]
        answer = (rerank if payload["model"] == "test-rerank" else judge)(texts)
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps({"choices": [{"message": {"content": json.dumps(answer)}}]}).encode()
        return response

    opener = Mock()
    opener.open.side_effect = open_request
    monkeypatch.setattr(gateway, "no_redirect_opener", lambda: opener)
    return requests


def register(order: tuple[Instruction, ...]) -> tuple[Outcome, MemorySource]:
    source = MemorySource({"culture": order})
    store = MemoryVectorStore()
    for instruction, vector in zip(order, [(1.0, 0.0), (0.8, 0.6)]):
        store.put("culture", instruction, vector)
    engine = Register(
        MemoryEmbedder({SPANISH.text: (1.0, 0.0)}), gateway.GatewayReranker(), gateway.ChatJudge(), store, source
    )
    return engine.register("culture", SPANISH.text, SPANISH.ref), source


def scores(rated: Callable[[str], float | None]) -> Answer:
    def answer(texts: list[str]) -> dict[str, Any]:
        rows = [(index, rated(text)) for index, text in enumerate(texts)]
        return {"scores": [{"index": index, "relevance_score": score} for index, score in rows if score is not None]}

    return answer


def verdicts(given: Callable[[str], str | None]) -> Answer:
    def answer(texts: list[str]) -> dict[str, Any]:
        rows = [(index, given(text)) for index, text in enumerate(texts)]
        return {"verdicts": [{"index": index, "verdict": verdict} for index, verdict in rows if verdict is not None]}

    return answer


def candidates(count: int) -> tuple[Candidate, ...]:
    return tuple(Candidate(Instruction(f"ref-{i}", f"old rule {i}"), 0.1) for i in range(count))


@pytest.mark.feature("instruction-register-rate-every-candidate")
def test_reranker_leaves_an_unscored_candidate_out_and_asks_for_every_index(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = answering(
        monkeypatch,
        scores({"old rule 0": 0.2, "old rule 2": 0.9}.get),
        verdicts(lambda text: "keep"),
    )
    items = candidates(3)

    ranked = gateway.GatewayReranker().rerank("new rule", items, 10)

    assert ranked == (Candidate(items[2].instruction, 0.9), Candidate(items[0].instruction, 0.2))
    assert requests[-1]["data"] == {
        "instruction": "new rule",
        "candidates": [{"index": i, "text": item.instruction.text} for i, item in enumerate(items)],
    }
    assert '"scores"' in requests[-1]["messages"][0]["content"]


@pytest.mark.feature("instruction-register-rate-every-candidate")
def test_a_rerank_row_without_a_score_drops_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    answering(
        monkeypatch,
        lambda texts: {
            "scores": [{"index": 0}, {"index": 1, "relevance_score": 0.9}, {"index": 2, "relevance_score": None}]
        },
        verdicts(lambda text: "keep"),
    )
    items = candidates(3)

    assert gateway.GatewayReranker().rerank("new rule", items, 10) == (Candidate(items[1].instruction, 0.9),)


@pytest.mark.feature("instruction-register-rate-every-candidate")
@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{"index": 0}],
        [{"index": 0, "verdict": "maybe"}],
        [{"index": 0, "verdict": "REPLACE"}],
        [{"index": 0, "verdict": True}],
        [{"index": 0, "verdict": "replace"}, {"index": 0, "verdict": "replace"}],
        [{"index": 0, "verdict": "replace"}, {"index": 0, "verdict": "keep"}],
        [{"index": 0, "verdict": "replace"}, {"index": 0}],
    ],
    ids=[
        "no-row",
        "no-verdict",
        "unknown-verdict",
        "upper-case",
        "boolean-verdict",
        "repeated-replace",
        "conflicting",
        "repeated-malformed",
    ],
)
def test_judge_keeps_a_candidate_without_one_clear_replace_verdict(
    monkeypatch: pytest.MonkeyPatch, rows: list[Any]
) -> None:
    requests = answering(
        monkeypatch,
        scores(lambda text: 0.9),
        lambda texts: {"verdicts": [*rows, {"index": 1, "verdict": "replace"}, {"index": 2, "verdict": "keep"}]},
    )

    judge = gateway.ChatJudge()

    assert judge.marks("new rule", candidates(3)) == (1,)
    assert judge.judge("new rule", candidates(3)) == ("ref-1",)
    assert '"verdicts"' in requests[-1]["messages"][0]["content"]


@pytest.mark.feature("instruction-register-rate-every-candidate")
@pytest.mark.parametrize(
    "rows",
    [
        [{"index": "0", "verdict": "replace"}],
        [{"index": True, "verdict": "replace"}],
        [{"index": 0.0, "verdict": "replace"}],
        [{"index": 3, "verdict": "replace"}],
        [{"index": 3, "verdict": "keep"}],
        [{"index": -1, "verdict": "replace"}],
        ["replace"],
        [[0, "replace"]],
        [None],
    ],
    ids=[
        "text-index",
        "boolean-index",
        "float-index",
        "index-past-end",
        "one-based-keep",
        "negative-index",
        "text-row",
        "list-row",
        "null-row",
    ],
)
def test_a_judge_row_with_a_bad_index_or_shape_keeps_every_candidate(
    monkeypatch: pytest.MonkeyPatch, rows: list[Any]
) -> None:
    answering(
        monkeypatch,
        scores(lambda text: 0.9),
        lambda texts: {"verdicts": [*rows, {"index": 1, "verdict": "replace"}, {"index": 2, "verdict": "keep"}]},
    )

    judge = gateway.ChatJudge()

    assert judge.marks("new rule", candidates(3)) == ()
    assert judge.judge("new rule", candidates(3)) == ()


@pytest.mark.feature("instruction-register-rate-every-candidate")
@ORDERS
def test_a_candidate_the_reranker_leaves_unscored_is_kept(
    monkeypatch: pytest.MonkeyPatch, order: tuple[Instruction, ...]
) -> None:
    requests = answering(
        monkeypatch,
        scores({ENGLISH.text: 0.9}.get),
        verdicts(lambda text: "replace"),
    )

    outcome, source = register(order)

    assert outcome == Outcome(SPANISH, ("english",), stored=True)
    assert source.entries("culture") == (UNRELATED,)
    assert [row["text"] for row in requests[-1]["data"]["candidates"]] == [ENGLISH.text]


@pytest.mark.feature("instruction-register-rate-every-candidate")
@ORDERS
def test_a_candidate_the_judge_gives_no_verdict_is_kept(
    monkeypatch: pytest.MonkeyPatch, order: tuple[Instruction, ...]
) -> None:
    answering(
        monkeypatch,
        scores(lambda text: 0.9),
        verdicts({ENGLISH.text: "replace"}.get),
    )

    outcome, source = register(order)

    assert outcome == Outcome(SPANISH, ("english",), stored=True)
    assert source.entries("culture") == (UNRELATED,)


@pytest.mark.feature("instruction-register-rate-every-candidate")
@ORDERS
def test_an_unrelated_line_survives_registration_in_either_order(
    monkeypatch: pytest.MonkeyPatch, order: tuple[Instruction, ...]
) -> None:
    requests = answering(
        monkeypatch,
        scores(lambda text: 0.9 if "ledger chat" in text else 0.1),
        verdicts(lambda text: "replace" if "English" in text else "keep"),
    )

    outcome, source = register(order)

    assert outcome == Outcome(SPANISH, ("english",), stored=True)
    assert source.entries("culture") == (UNRELATED,)
    assert [row["text"] for row in requests[-2]["data"]["candidates"]] == [item.text for item in order]


@pytest.mark.feature("instruction-register-rate-every-candidate")
@ORDERS
def test_the_run_five_rerank_answer_sends_only_the_first_candidate_to_the_judge(
    monkeypatch: pytest.MonkeyPatch, order: tuple[Instruction, ...]
) -> None:
    requests = answering(
        monkeypatch,
        lambda texts: {"scores": [{"index": 0, "relevance_score": 0.9}]},
        verdicts(lambda text: "replace" if "English" in text else "keep"),
    )

    outcome, source = register(order)

    removed = ("english",) if order[0] == ENGLISH else ()
    assert outcome == Outcome(SPANISH, removed, stored=True)
    assert source.entries("culture") == tuple(item for item in order if item.ref not in removed)
    assert [row["text"] for row in requests[-1]["data"]["candidates"]] == [order[0].text]
