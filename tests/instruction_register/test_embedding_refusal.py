import io
import json
import urllib.error
from email.message import Message
from typing import Any

import pytest

from hooks.memory import embedding_process
from hooks.memory.embeddings import EmbeddingModel, TransientEmbeddingError
from scripts.instruction_register import engine, gateway, swarm
from scripts.instruction_register.fakes import MemoryJudge, MemoryReranker, MemorySource, MemoryVectorStore
from scripts.instruction_register.model import Instruction
from scripts.instruction_register.ports import VectorStore
from scripts.instruction_register.redis_store import RedisVectorStore


class ResponseBody(io.BytesIO):
    def __init__(self, data: bytes, reads: list[int | None]) -> None:
        super().__init__(data)
        self.reads = reads

    def read(self, size: int | None = -1) -> bytes:
        self.reads.append(size)
        return super().read(size)


class EmbeddingHTTP:
    def __init__(self) -> None:
        self.requests: list[str] = []
        self.reads: list[int | None] = []
        self.failures: dict[str, tuple[int, bytes] | Exception] = {}

    def open(self, request: Any, timeout: int) -> io.BytesIO:
        assert timeout == 30
        text = json.loads(request.data)["input"][0]
        self.requests.append(text)
        failure = self.failures.get(text)
        if isinstance(failure, Exception):
            raise failure
        if failure is not None:
            status, data = failure
            raise urllib.error.HTTPError(
                request.full_url, status, "rejected", Message(), ResponseBody(data, self.reads)
            )
        return io.BytesIO(
            json.dumps({"model": "test-embedding", "data": [{"index": 0, "embedding": [1.0, 0.0]}]}).encode()
        )


@pytest.fixture
def http(monkeypatch: pytest.MonkeyPatch) -> EmbeddingHTTP:
    for name, value in {
        "URL": "https://embedding.invalid/v1",
        "KEY": "test-key",
        "EMBED_MODEL": "test-embedding",
        "EMBED_DIMENSION": "2",
    }.items():
        monkeypatch.setenv(f"AGENTIHOOKS_INSTRUCTION_REGISTER_{name}", value)
    state = EmbeddingHTTP()
    monkeypatch.setattr(embedding_process, "no_redirect_opener", lambda: state)
    return state


def content_refusal() -> bytes:
    return b'{"error":{"code":"content_policy_violation","message":"sensitive-provider-detail"}}'


def litellm_refusal() -> bytes:
    """The LiteLLM proxy content refusal body documented at https://docs.litellm.ai/docs/exception_mapping."""
    return json.dumps(
        {
            "error": {
                "message": "litellm.ContentPolicyViolationError: AzureException - The response was filtered due to "
                "the prompt triggering Azure OpenAI's content management policy...",
                "type": None,
                "param": None,
                "code": "400",
                "provider_specific_fields": {
                    "innererror": {
                        "code": "ResponsibleAIPolicyViolation",
                        "content_filter_result": {
                            "hate": {"filtered": True, "severity": "high"},
                            "jailbreak": {"filtered": False, "detected": False},
                            "self_harm": {"filtered": False, "severity": "safe"},
                            "sexual": {"filtered": False, "severity": "safe"},
                            "violence": {"filtered": True, "severity": "medium"},
                        },
                    }
                },
            }
        }
    ).encode()


def register(source: MemorySource, store: VectorStore) -> engine.Register:
    return engine.Register(
        engine.FailFastEmbedder(gateway.GatewayEmbedder()), MemoryReranker(), MemoryJudge(), store, source
    )


@pytest.mark.feature("instruction-register-embedding-refusal")
@pytest.mark.parametrize(
    "body",
    [
        b'{"error":{"code":"content_policy_violation"}}',
        b'{"error":{"code":"content_filter"}}',
        b'{"error":{"type":"content_policy_violation"}}',
        b'{"error":{"code":null,"type":"content_policy_violation"}}',
        b'{"error":{"code":"content_policy_violation"}}'.ljust(2 << 20, b" "),
        litellm_refusal(),
        b'{"error":{"message":"refused","type":"content_policy_violation","param":null,"code":"400"}}',
        b'{"error":{"message":"refused","type":"content_filter","param":null,"code":"400"}}',
    ],
    ids=[
        "policy-code",
        "filter-code",
        "policy-type",
        "null-code-policy-type",
        "exact-limit",
        "litellm-documented",
        "litellm-policy-type",
        "litellm-filter-type",
    ],
)
def test_gateway_preserves_a_typed_safe_line_refusal(http: EmbeddingHTTP, body: bytes) -> None:
    http.failures["refused"] = (400, body)
    provider = embedding_process.Provider(
        EmbeddingModel("test-embedding", 2), "https://embedding.invalid/v1/embeddings", "test-key"
    )
    with pytest.raises(ValueError) as provider_error:
        provider.embed(["refused"])
    assert provider_error.type.__name__ == "EmbeddingRefusalError"
    assert str(provider_error.value) == "embedding provider refused this input"
    http.requests.clear()
    embedder = engine.FailFastEmbedder(gateway.GatewayEmbedder())
    with pytest.raises(ValueError) as error:
        embedder.embed("refused")
    assert error.type.__name__ == "EmbeddingRefusal"
    assert str(error.value) == "instruction embedding refused this line"
    assert embedder.embed("good-after") == (1.0, 0.0)
    assert http.requests == ["refused", "good-after"]


@pytest.mark.feature("instruction-register-embedding-refusal")
def test_reindex_reports_a_refusal_and_indexes_later_lines(http: EmbeddingHTTP) -> None:
    entries = tuple(Instruction(text, text) for text in ("good-before", "refused", "good-after"))
    source = MemorySource({"seat": entries})
    store = MemoryVectorStore()
    http.failures["refused"] = (400, content_refusal())
    outcomes = register(source, store).reindex("seat")
    assert [(item.instruction.ref, item.stored, item.reason) for item in outcomes] == [
        ("good-before", True, ""),
        ("refused", False, "embed: instruction embedding refused this line"),
        ("good-after", True, ""),
    ]
    assert set(store.references("seat")) == {"good-before", "good-after"}
    assert source.entries("seat") == entries
    assert http.requests == ["good-before", "refused", "good-after"]


@pytest.mark.feature("instruction-register-embedding-refusal")
def test_backfill_skips_only_the_refused_line_and_preserves_incoming_registration(http: EmbeddingHTTP) -> None:
    import fakeredis

    entries = tuple(Instruction(text, text) for text in ("known", "refused", "good-after", "incoming"))
    source = MemorySource({"seat": entries})
    client: Any = fakeredis.FakeRedis(decode_responses=True)
    store = RedisVectorStore(client)
    store.put("seat", entries[0], (0.0, 1.0))
    http.failures["refused"] = (400, content_refusal())
    current = register(source, store)
    failures = swarm.index_missing(current, client, "seat", "incoming")
    assert [(item.instruction.ref, item.stored, item.reason) for item in failures] == [
        ("refused", False, "embed: instruction embedding refused this line")
    ]
    assert set(store.references("seat")) == {"known", "good-after"}
    assert current.register("seat", entries[-1].text, entries[-1].ref).stored
    assert set(store.references("seat")) == {"known", "good-after", "incoming"}
    assert http.requests == ["refused", "good-after", "incoming"]
    assert source.entries("seat") == entries


@pytest.mark.feature("instruction-register-embedding-refusal")
@pytest.mark.parametrize(
    ("status", "body"),
    [
        (400, b'{"error":{"code":"invalid_model"}}'),
        (400, b'{"error":{"message":"content_policy_violation"}}'),
        (400, b'{"error":{"code":1010,"type":"content_policy_violation"}}'),
        (400, b'{"error":{"code":"1010","type":"content_policy_violation"}}'),
        (
            400,
            b'{"error":{"message":"litellm.BadRequestError: bad input","type":"invalid_request_error","param":null,"code":"400"}}',
        ),
        (400, b'{"error":{"type":null,"code":"400"}}'),
        (400, b'{"error":{"message":"x litellm.ContentPolicyViolationError: refused","type":null,"code":"400"}}'),
        (400, b'{"error":{"message":"litellm.ContentPolicyViolationErrorX: refused","type":null,"code":"400"}}'),
        (400, b"Cloudflare error 1010"),
        (400, b"{"),
        (400, b"[]"),
        (400, b'{"error":null}'),
        (400, b'{"error":[]}'),
        (400, b'{"error":{"code":["content_policy_violation"]}}'),
        (400, b'{"error":{"code":"content_policy_violation"},"unused":NaN}'),
        (400, b"[" * 2000 + b"]" * 2000),
        (400, content_refusal() + b" " * (2 << 20)),
        (301, content_refusal()),
        (401, content_refusal()),
        (403, content_refusal()),
        (404, content_refusal()),
        (429, content_refusal()),
        (500, content_refusal()),
        (503, content_refusal()),
    ],
    ids=[
        "invalid-model",
        "message-only",
        "cloudflare-code",
        "string-cloudflare-code",
        "litellm-bad-request",
        "litellm-no-message",
        "litellm-marker-inside",
        "litellm-marker-unterminated",
        "cloudflare-page",
        "malformed",
        "array",
        "null-error",
        "array-error",
        "array-code",
        "nonfinite",
        "nested",
        "oversized",
        "redirect",
        "unauthorized",
        "forbidden",
        "not-found",
        "rate-limit",
        "server-error",
        "unavailable",
    ],
)
def test_noncontent_errors_still_stop_later_embedding_calls(http: EmbeddingHTTP, status: int, body: bytes) -> None:
    entries = tuple(Instruction(text, text) for text in ("failed", "good-after"))
    source = MemorySource({"seat": entries})
    store = MemoryVectorStore()
    http.failures["failed"] = (status, body)
    outcomes = register(source, store).reindex("seat")
    assert [item.stored for item in outcomes] == [False, False]
    assert outcomes[0].reason == "embed: instruction embedding request failed"
    assert (
        outcomes[1].reason == "embed: skipped after an earlier embedding failure: instruction embedding request failed"
    )
    assert http.requests == ["failed"]
    assert store.references("seat") == ()
    assert source.entries("seat") == entries


@pytest.mark.feature("instruction-register-embedding-refusal")
@pytest.mark.parametrize("status", [429, 500, 503])
def test_provider_outages_stay_retryable_and_a_fresh_bulk_operation_recovers(http: EmbeddingHTTP, status: int) -> None:
    http.failures["outage"] = (status, content_refusal())
    provider = embedding_process.Provider(
        EmbeddingModel("test-embedding", 2), "https://embedding.invalid/v1/embeddings", "test-key"
    )
    with pytest.raises(TransientEmbeddingError, match="^embedding provider unavailable$"):
        provider.embed(["outage"])
    http.requests.clear()
    entries = tuple(Instruction(text, text) for text in ("outage", "good-after"))
    source = MemorySource({"seat": entries})
    store = MemoryVectorStore()
    current = register(source, store)
    assert not any(item.stored for item in current.reindex("seat"))
    assert http.requests == ["outage"]
    http.failures.clear()
    assert not any(item.stored for item in current.reindex("seat"))
    assert http.requests == ["outage"]
    assert all(item.stored for item in register(source, store).reindex("seat"))
    assert http.requests == ["outage", "outage", "good-after"]
    assert set(store.references("seat")) == {"outage", "good-after"}


@pytest.mark.feature("instruction-register-embedding-refusal")
def test_a_refusal_does_not_disable_the_later_outage_latch(http: EmbeddingHTTP) -> None:
    source = MemorySource({"seat": [Instruction(text, text) for text in ("refused", "outage", "good-after")]})
    http.failures["refused"] = (400, content_refusal())
    http.failures["outage"] = TimeoutError("sensitive-provider-detail")
    outcomes = register(source, MemoryVectorStore()).reindex("seat")
    assert outcomes[0].reason == "embed: instruction embedding refused this line"
    assert outcomes[1].reason == "embed: instruction embedding request failed"
    assert (
        outcomes[2].reason == "embed: skipped after an earlier embedding failure: instruction embedding request failed"
    )
    assert http.requests == ["refused", "outage"]
    assert not any(item.stored for item in outcomes)


@pytest.mark.feature("instruction-register-embedding-refusal")
def test_refusal_response_reads_are_bounded(http: EmbeddingHTTP) -> None:
    http.failures["refused"] = (400, content_refusal())
    with pytest.raises(ValueError):
        gateway.GatewayEmbedder().embed("refused")
    assert http.reads == [(2 << 20) + 1]
