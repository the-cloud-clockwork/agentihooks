import argparse
import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, NoReturn, TypeGuard

from hooks.memory import archive, embeddings
from hooks.memory.api.ingest import Grant, owned
from hooks.memory.catalog import Catalog
from hooks.memory.embeddings import EmbeddingModel, EmbeddingRefusalError, TransientEmbeddingError
from hooks.memory.index_worker import IndexWorker, Limits, Target

PREFIX = "AGENTIHOOKS_SESSION_"
REQUIRED = (
    "CATALOG",
    "EMBED_CORPUS",
    "EMBED_PROJECTS",
    "EMBED_GENERATION",
    "EMBED_MODEL",
    "EMBED_DIMENSION",
    "EMBED_URL",
    "EMBED_TOKEN",
)
ACTIVE_SESSIONS = (
    "SELECT c.session_uid, c.chunker_version FROM chunk_cutover c JOIN session_record r "
    "ON r.access_domain = c.access_domain AND r.session_uid = c.session_uid "
    "WHERE c.access_domain = ? AND r.state = 'retained' AND c.session_uid > ? ORDER BY c.session_uid LIMIT ?"
)


def refuse_constant(_: str) -> NoReturn:
    raise ValueError("embedding provider returned a non finite value")


def no_redirect_opener() -> urllib.request.OpenerDirector:
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(),
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


def _json_object(value: object) -> TypeGuard[dict[str, Any]]:
    return isinstance(value, dict)


REFUSALS = ("content_policy_violation", "content_filter")
LITELLM_REFUSAL = "litellm.ContentPolicyViolationError:"


def _refused_detail(detail: dict[str, Any]) -> bool:
    """A refusal by its error object. LiteLLM writes the HTTP status string as the code, so under that code a refusal
    is marked by its type or by the message prefix of LiteLLM's ContentPolicyViolationError."""
    code = detail.get("code")
    if code is None:
        return detail.get("type") in REFUSALS
    if code != "400":
        return code in REFUSALS
    message = detail.get("message")
    return detail.get("type") in REFUSALS or (isinstance(message, str) and message.startswith(LITELLM_REFUSAL))


def _content_refused(error: urllib.error.HTTPError) -> bool:
    if error.code != 400:
        return False
    try:
        data = error.read((2 << 20) + 1)
        if len(data) > 2 << 20:
            return False
        body: Any = json.loads(data, parse_constant=refuse_constant)
    except (ValueError, RecursionError, OSError, http.client.HTTPException):
        return False
    if not _json_object(body):
        return False
    detail = body.get("error")
    if not _json_object(detail):
        return False
    return _refused_detail(detail)


@dataclass(frozen=True)
class Provider:
    model: EmbeddingModel
    url: str
    token: str = field(repr=False)
    response_models: tuple[str, ...] = ()
    user_agent: str | None = None
    headers: tuple[tuple[str, str], ...] = field(default=(), repr=False)

    def embed(self, texts: list[str]) -> list[list[float]]:
        payload = json.dumps({"model": self.model.model, "input": texts}).encode()
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        if self.user_agent is not None:
            headers["User-Agent"] = self.user_agent
        headers.update(self.headers)
        request = urllib.request.Request(self.url, data=payload, headers=headers, method="POST")
        try:
            with no_redirect_opener().open(request, timeout=30) as response:
                data = response.read((2 << 20) + 1)
        except urllib.error.HTTPError as error:
            if _content_refused(error):
                raise EmbeddingRefusalError("embedding provider refused this input") from None
            if error.code != 429 and error.code < 500:
                raise ValueError("embedding provider refused the request") from None
            raise TransientEmbeddingError("embedding provider unavailable") from None
        except (OSError, http.client.HTTPException):
            raise TransientEmbeddingError("embedding provider unavailable") from None
        if len(data) > 2 << 20:
            raise ValueError("embedding response exceeds 2 MiB")
        body = json.loads(data, parse_constant=refuse_constant)
        if body["model"] != self.model.model and body["model"] not in self.response_models:
            raise ValueError("embedding provider returned another model")
        rows = sorted(body["data"], key=lambda item: item["index"])
        if [item["index"] for item in rows] != list(range(len(texts))):
            raise ValueError("embedding provider returned invalid indices")
        return embeddings.checked(self.model, texts, [item["embedding"] for item in rows])


@dataclass(frozen=True)
class Settings:
    catalog: str
    grant: Grant
    generation: str
    provider: Provider
    limits: Limits
    session_limit: int


def checked_url(url: str) -> str:
    """The embeddings URL, refused with credentials, a query or a fragment, or unless HTTPS or loopback HTTP."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("embedding URL must not carry credentials, query parameters or a fragment")
    if not parsed.hostname or (
        parsed.scheme != "https"
        and not (parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1"))
    ):
        raise ValueError("embedding URL requires HTTPS or loopback HTTP")
    return url


def configure(environ: dict) -> Settings:
    if not all(environ.get(PREFIX + key) for key in REQUIRED):
        raise SystemExit("session embedding configuration is required: " + ", ".join(REQUIRED))
    projects = json.loads(environ[PREFIX + "EMBED_PROJECTS"])
    if (
        not isinstance(projects, list)
        or not projects
        or any(not isinstance(item, str) or not item for item in projects)
    ):
        raise ValueError("embedding projects must be a nonempty JSON array of project names")
    url = checked_url(environ[PREFIX + "EMBED_URL"])
    model = embeddings.require(
        EmbeddingModel(environ[PREFIX + "EMBED_MODEL"], int(environ[PREFIX + "EMBED_DIMENSION"]))
    )
    limits = Limits(
        *(
            int(environ.get(PREFIX + key, default))
            for key, default in (("EMBED_BATCH_SIZE", "32"), ("EMBED_BATCH_CHARS", "64000"), ("EMBED_MAX_BATCHES", "8"))
        )
    )
    session_limit = int(environ.get(PREFIX + "EMBED_SESSION_LIMIT", "100"))
    if min(limits.batch_size, limits.batch_chars, limits.max_batches, session_limit) < 1:
        raise ValueError("embedding bounds must be positive")
    grant = Grant("session-embedding-process", environ[PREFIX + "EMBED_CORPUS"], frozenset(projects))
    return Settings(
        environ[PREFIX + "CATALOG"],
        grant,
        environ[PREFIX + "EMBED_GENERATION"],
        Provider(model, url, environ[PREFIX + "EMBED_TOKEN"]),
        limits,
        session_limit,
    )


@dataclass
class ScopedProvider:
    worker: IndexWorker
    settings: Settings

    @property
    def model(self) -> EmbeddingModel:
        return self.settings.provider.model

    def embed(self, texts: list[str]) -> list[list[float]]:
        grant = self.settings.grant
        batch = self.worker._batch(grant.corpus, self.settings.generation)
        if [chunk["preview"] for chunk in batch] != texts:
            raise archive.EvidenceRefused("embedding batch changed before authorization")
        for chunk in batch:
            session_uid: str = chunk["session_uid"]
            session = self.worker.catalog.session(grant.corpus, session_uid)
            if (
                chunk["access_domain"] != grant.corpus
                or not owned(session_uid, grant.projects)
                or not set(chunk["project_ids"]).issubset(grant.projects)
                or session is None
                or session["state"] != "retained"
            ):
                raise archive.EvidenceRefused("embedding batch is outside the grant or no longer retained")
        return self.settings.provider.embed(texts)


def cycle(worker: IndexWorker, settings: Settings, after: str) -> dict:
    grant, generation = settings.grant, settings.generation
    rows = worker.catalog.db.execute(ACTIVE_SESSIONS, (grant.corpus, after, settings.session_limit)).fetchall()
    skipped = 0
    for uid, version in rows:
        try:
            worker.enqueue(grant, Target(grant.corpus, uid, version, generation), time.time())
        except archive.EvidenceRefused:
            skipped += 1
    report = worker.drain(ScopedProvider(worker, settings), grant.corpus, generation, time.time())
    return {**report, "skipped": skipped, "after": rows[-1][0] if len(rows) == settings.session_limit else ""}


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description="Run one bounded session embedding pass.").parse_args(argv)
    settings = configure(dict(os.environ))
    catalog = Catalog(settings.catalog)
    try:
        worker = IndexWorker(catalog, settings.limits)
        worker.register(settings.grant.corpus, settings.generation, settings.provider.model)
        after = ""
        while True:
            report = cycle(worker, settings, after)
            print(json.dumps(report), flush=True)
            after = report["after"]
            if not after:
                break
    finally:
        catalog.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
