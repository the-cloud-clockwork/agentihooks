import io
import json
import os
import subprocess
import sys
from email.message import Message
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest
import yaml

from scripts import release_changelog as rc

pytestmark = pytest.mark.unit

ACCESS = {"Authorization": "Bearer k1", "Cf-Access-Client-Id": "a1"}


def _words(n: int) -> str:
    return " ".join(["word"] * n)


def _change(number=7, **fields) -> rc.Change:
    return rc.Change(
        **{
            "sha": "a" * 40,
            "number": number,
            "title": "Do it",
            "date": "2026-10-28",
            "stat": "1 file changed",
            **fields,
        }
    )


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for var, value in {
        "GIT_AUTHOR_NAME": "a",
        "GIT_AUTHOR_EMAIL": "a@x",
        "GIT_COMMITTER_NAME": "a",
        "GIT_COMMITTER_EMAIL": "a@x",
        "GIT_AUTHOR_DATE": "2026-10-27T10:00:00Z",
        "GIT_COMMITTER_DATE": "2026-10-27T10:00:00Z",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
    }.items():
        monkeypatch.setenv(var, value)
    _git(tmp_path, "init", "-q", "-b", "dev")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _commit(repo, subject, name="f"):
    (repo / name).write_text(subject + "\n")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", subject)
    return _git(repo, "rev-parse", "HEAD")


def _promote(repo, graded, tag):
    tree = _git(repo, "rev-parse", f"{graded}^{{tree}}")
    message = f"Promote green dev to main\n\nGraded dev revision: {graded}\n\nTests: x"
    sha = _git(repo, "commit-tree", tree, "-p", graded, "-m", message)
    _git(repo, "tag", tag, sha)
    return sha


@pytest.mark.parametrize("count", [20, 21, 99, 100])
def test_check_words_accepts_twenty_to_one_hundred_and_collapses_whitespace(count, capsys):
    assert rc.check_words("  " + _words(count).replace(" ", " \n ", 1) + "\n") == _words(count)
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("count", [0, 19, 101])
def test_check_words_warns_outside_the_bounds_and_keeps_the_text(count, capsys):
    assert rc.check_words(_words(count), 7) == _words(count)
    assert capsys.readouterr().err == f"warning: #7 has {count} words, outside 20 to 100\n"


def test_check_words_names_a_direct_commit_in_the_warning(capsys):
    assert rc.check_words(_words(116)) == _words(116)
    assert capsys.readouterr().err == "warning: direct commit has 116 words, outside 20 to 100\n"


def test_word_count_splits_on_any_whitespace():
    assert rc.word_count("a\tb\nc  d") == 4


def test_write_entry_returns_the_first_valid_answer_without_retry():
    calls = []
    assert rc.write_entry(_change(), lambda c: calls.append(c) or _words(30)) == _words(30)
    assert len(calls) == 1


@pytest.mark.parametrize("first", [rc.MarkupError, rc.ModelError])
def test_write_entry_retries_once_after_a_failure(first, capsys):
    answers = iter([first, _words(25)])

    def ask(change):
        answer = next(answers)
        if answer is first:
            raise first("bad")
        return answer

    assert rc.write_entry(_change(), ask) == _words(25)
    assert capsys.readouterr().err == "#7 attempt 1: bad\n"


@pytest.mark.feature("release-changelog-word-window-warning")
def test_write_entry_publishes_an_answer_outside_the_word_window_with_a_warning(capsys):
    calls = []
    assert rc.write_entry(_change(15901), lambda c: calls.append(c) or _words(116)) == _words(116)
    assert len(calls) == 1
    assert capsys.readouterr().err == "warning: #15901 has 116 words, outside 20 to 100\n"


@pytest.mark.feature("release-changelog-title-fallback")
def test_write_entry_publishes_the_title_with_a_warning_after_two_failures(capsys: pytest.CaptureFixture[str]) -> None:
    answers = iter([rc.ModelError("down"), "# heading " + _words(25)])

    def ask(change: rc.Change) -> str:
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    assert rc.write_entry(_change(15932, title="Keep  the\nrelease green"), ask) == "Keep the release green"
    assert capsys.readouterr().err == (
        "#15932 attempt 1: down\n"
        "#15932 attempt 2: markup in the explanation\n"
        "warning: #15932 published its title after 2 failed attempts: markup in the explanation\n"
    )


@pytest.mark.feature("release-changelog-title-fallback")
@pytest.mark.parametrize(
    ("number", "title", "note"),
    [
        (15940, "Fix ```the fence```", "Pull request 15940."),
        (15941, "Allow <script> in titles", "Pull request 15941."),
        (15942, "", "Pull request 15942."),
        (None, "  ", "Direct commit aaaaaaaaaaaa."),
    ],
)
def test_write_entry_never_publishes_markup_or_an_empty_title(
    number: int | None, title: str, note: str, capsys: pytest.CaptureFixture[str]
) -> None:
    def ask(change: rc.Change) -> str:
        raise rc.ModelError("down")

    change = rc.Change("a" * 40, number, title, "2026-10-28", "1 file changed")
    assert rc.write_entry(change, ask) == note
    assert "failed attempts: down\n" in capsys.readouterr().err


@pytest.mark.feature("release-changelog-truncated-body")
def test_ask_model_turns_a_truncated_body_into_a_model_error() -> None:
    class Truncated(_Response):
        def read(self, *args: object) -> bytes:
            raise IncompleteRead(b'{"choices"')

    with pytest.raises(rc.ModelError, match="^sonnet: IncompleteRead$"):
        rc.ask_model(_change(), "https://gw", ACCESS, "sonnet", lambda request, timeout: Truncated(b""))


def test_previous_tag_orders_by_version_and_ignores_prereleases():
    tags = ["v2.17.9", "v2.17.10", "v2.17.100", "v2.17.11rc1", "latest", "v2.16.200"]
    assert rc.previous_tag("v2.17.100", tags) == "v2.17.10"
    assert rc.previous_tag("v2.17.10", tags) == "v2.17.9"
    assert rc.previous_tag("v2.17.9", tags) == "v2.16.200"
    assert rc.previous_tag("v2.16.200", tags) == ""


def test_graded_revision_reads_the_promotion_commit(repo):
    graded = _commit(repo, "One (#1)")
    promoted = _promote(repo, graded, "v1.0.1")
    _git(repo, "tag", "-a", "-m", "annotated", "v1.0.2", promoted)
    assert rc.graded_revision("v1.0.1") == graded
    assert rc.graded_revision("v1.0.2") == graded


@pytest.mark.parametrize("text", ["# Heading", "a <b> tag", "a </b> tag", "a <!-- c -->", "a [link](x)", "a ```fence"])
def test_check_words_refuses_markup(text):
    with pytest.raises(rc.MarkupError, match="^markup in the explanation$"):
        rc.check_words(f"{text} {_words(25)}")


@pytest.mark.parametrize("text", ["Fixes #8338", "keeps 2 < 3 retries", "renames `run_tick`"])
def test_check_words_accepts_plain_text_that_only_resembles_markup(text):
    assert rc.check_words(f"{text} {_words(25)}") == f"{text} {_words(25)}"


@pytest.mark.parametrize("tag", ["latest", "v1.0", "v1.0.1rc1"])
def test_version_refuses_a_tag_that_is_not_a_stable_release(tag):
    with pytest.raises(ValueError, match=f"^{tag} is not a stable release tag$"):
        rc.version(tag)


def test_graded_revision_refuses_a_commit_without_one_even_above_a_promotion(repo):
    promoted = _promote(repo, _commit(repo, "One (#1)"), "v1.0.1")
    plain = _git(repo, "commit-tree", f"{promoted}^{{tree}}", "-p", promoted, "-m", "Plain")
    with pytest.raises(ValueError, match=f"^{plain} records no graded dev revision$"):
        rc.graded_revision(plain)


def test_run_fails_on_a_failing_command(repo):
    with pytest.raises(subprocess.CalledProcessError):
        rc.run("git", "rev-parse", "no-such-ref")


def test_collect_changes_lists_first_parent_changes_newest_first(repo):
    base = _commit(repo, "Base (#1)")
    _git(repo, "checkout", "-q", "-b", "side")
    _commit(repo, "Side work", "s")
    _git(repo, "checkout", "-q", "dev")
    _git(repo, "merge", "-q", "--no-ff", "-m", "Add a thing (#12)", "side")
    first = _git(repo, "rev-parse", "HEAD")
    second = _commit(repo, "Direct fix", "h")
    _commit(repo, "Later\n\nTwo lines (#99)", "i")
    changes = rc.collect_changes(base, second)
    assert [(c.sha, c.number, c.title, c.date) for c in changes] == [
        (second, None, "Direct fix", "2026-10-27"),
        (first, 12, "Add a thing", "2026-10-27"),
    ]
    assert changes[0].stat == "1 file changed, 1 insertion(+)"
    assert {c.author for c in changes} == {"a"}
    assert rc.collect_changes(second, "HEAD")[0].title == "Later"


def test_collect_changes_without_previous_reads_the_whole_history(repo):
    _commit(repo, "Base (#1)")
    head = _commit(repo, "Two (#2)", "g")
    assert [c.number for c in rc.collect_changes("", head)][:1] == [2]


def test_fetch_pull_requests_batches_and_fills_author_and_body(monkeypatch):
    monkeypatch.setattr(rc, "BATCH", 2)
    queries = []

    def graphql(query):
        queries.append(query)
        return {"repository": {"p1": {"author": {"login": "ann"}, "body": "why"}, "p2": {"author": None, "body": None}}}

    changes = [_change(1), _change(None, author="git"), _change(2), _change(3, author="git")]
    rc.fetch_pull_requests(changes, "org/repo", graphql)
    assert [(c.author, c.body) for c in changes] == [("ann", "why"), ("git", ""), ("ghost", ""), ("git", "")]
    field = "p{0}: issueOrPullRequest(number: {0}) {{ ... on PullRequest {{ author {{ login }} body }} }}"
    assert queries == [
        f'{{ repository(owner: "org", name: "repo") {{ {field.format(1)} {field.format(2)} }} }}',
        f'{{ repository(owner: "org", name: "repo") {{ {field.format(3)} }} }}',
    ]


def test_prompt_carries_title_number_stat_and_a_bounded_body(monkeypatch):
    monkeypatch.setattr(rc, "BODY_CHARS", 3)
    system, user = rc.prompt(_change(body="abcdef"))
    assert system == {"role": "system", "content": rc.SYSTEM}
    assert "20 to 100 words" in rc.SYSTEM
    assert user == {
        "role": "user",
        "content": "Title: Do it\nPull request: #7\nDiff stat: 1 file changed\n\nDescription:\nabc",
    }


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_ask_model_posts_chat_completion_with_the_key_reference():
    seen = {}

    def opener(request, timeout):
        seen.update(
            url=request.full_url,
            auth=request.get_header("Authorization"),
            access=request.get_header("Cf-access-client-id"),
            type=request.get_header("Content-type"),
            agent=request.get_header("User-agent"),
            body=json.loads(request.data),
            timeout=timeout,
        )
        return _Response(json.dumps({"choices": [{"message": {"content": "text"}}]}).encode())

    assert rc.ask_model(_change(), "https://gw/", ACCESS, "sonnet", opener) == "text"
    assert seen["url"] == "https://gw/v1/chat/completions"
    assert seen["auth"] == "Bearer k1"
    assert seen["access"] == "a1"
    assert seen["type"] == "application/json"
    assert seen["agent"] == "agentihooks-changelog"
    assert seen["timeout"] == rc.TIMEOUT_S
    assert seen["body"] == {"model": "sonnet", "messages": rc.prompt(_change()), "max_tokens": 400}


def test_gateway_headers_carry_the_key_and_the_access_pair_by_name():
    env = {rc.KEY_VAR: "k", "CF_ACCESS_CLIENT_ID": "i", "CF_ACCESS_CLIENT_SECRET": "s", "OTHER": "o"}
    assert rc.gateway_headers(env) == {
        "Authorization": "Bearer k",
        "Cf-Access-Client-Id": "i",
        "Cf-Access-Client-Secret": "s",
    }


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (HTTPError("u", 401, "no", Message(), io.BytesIO(b"")), "^sonnet: HTTP 401$"),
        (URLError("down"), "^sonnet: URLError$"),
        (TimeoutError(), "^sonnet: TimeoutError$"),
    ],
)
def test_ask_model_reports_transport_failures_without_the_key(error, message):
    def opener(request, timeout):
        raise error

    with pytest.raises(rc.ModelError, match=message):
        rc.ask_model(_change(), "https://gw", ACCESS, "sonnet", opener)


@pytest.mark.parametrize(
    "payload",
    [b"not json", b"{}", b'{"choices": []}', b'{"choices": [null]}', b'{"choices": [{"message": {"content": null}}]}'],
)
def test_ask_model_refuses_an_unreadable_answer(payload):
    with pytest.raises(rc.ModelError, match="^sonnet: unreadable response$"):
        rc.ask_model(_change(), "https://gw", ACCESS, "sonnet", lambda request, timeout: _Response(payload))


def _refusal(code: int, body: bytes, headers: dict[str, str] | None = None) -> HTTPError:
    message = Message()
    for name, value in (headers or {}).items():
        message[name] = value
    return HTTPError("u", code, "no", message, io.BytesIO(body))


def _refused(error: Exception, access: dict[str, str] = ACCESS) -> str:
    def opener(request: object, timeout: float) -> None:
        raise error

    with pytest.raises(rc.ModelError) as raised:
        rc.ask_model(_change(), "https://gw", access, "sonnet", opener)
    return str(raised.value)


class _UnreadableBody(io.BytesIO):
    def __init__(self, failure: Exception) -> None:
        super().__init__()
        self.failure = failure

    def read(self, size: int | None = -1) -> bytes:
        raise self.failure


@pytest.mark.feature("release-changelog-refusal-reason")
def test_ask_model_keeps_the_litellm_refusal_type_and_message() -> None:
    refusal = {
        "error": {
            "message": "Budget has been exceeded! Key=agentihooks-changelog-prod (sk-...zz9Q) Current cost: 5.0011, "
            "Max budget: 5.0",
            "type": "budget_exceeded",
            "param": None,
            "code": "422",
        }
    }
    headers = {"server": "cloudflare", "content-type": "application/json"}
    assert _refused(_refusal(422, json.dumps(refusal).encode(), headers)) == (
        "sonnet: HTTP 422: litellm budget_exceeded: Budget has been exceeded! Key=agentihooks-changelog-prod ([redacted]) "
        "Current cost: 5.0011, Max budget: 5.0"
    )


@pytest.mark.feature("release-changelog-refusal-reason")
def test_ask_model_quotes_the_cloudflare_block_page_and_its_ray() -> None:
    page = (
        b"<!DOCTYPE html><html><head><title>Attention Required! | Cloudflare</title>"
        b"<STYLE>\nbody { color: red }\n</STYLE><script>\nvar cf = 1;\n</script ></head>"
        b"<body><h1>Sorry, you have been blocked</h1></body></html>"
    )
    headers = {"server": "cloudflare", "cf-ray": "9f8e7d6c5b4e3210-FRA", "content-type": "text/html; charset=UTF-8"}
    assert _refused(_refusal(403, page, headers)) == (
        "sonnet: HTTP 403: Attention Required! | Cloudflare Sorry, you have been blocked, "
        "cloudflare ray 9f8e7d6c5b4e3210-FRA"
    )


@pytest.mark.feature("release-changelog-refusal-reason")
@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (b'{"detail": "Not authenticated"}', '{"detail": "Not authenticated"}'),
        (b'["refused"]', '["refused"]'),
        (b'{"error": "flat"}', '{"error": "flat"}'),
        (b'{"error": {"message": "no type"}}', "litellm no type"),
        (b'{"error": {"param": null}}', '{"error": {"param": null}}'),
        (b"refused \xff here", "refused \N{REPLACEMENT CHARACTER} here"),
        (b"secret k1", "secret [redacted]"),
        (b"risk-based refusal", "risk-based refusal"),
        (b'{"detail":"refus\\u00e9 &amp; logged"}', '{"detail": "refus\\u00e9 & logged"}'),
    ],
    ids=[
        "detail",
        "list",
        "flat-error",
        "message-only",
        "error-says-nothing",
        "invalid-utf8",
        "plain-text-key",
        "word-ending-in-sk",
        "escapes-decoded",
    ],
)
def test_ask_model_quotes_a_refusal_that_is_not_a_litellm_error_object(body: bytes, reason: str) -> None:
    assert _refused(_refusal(401, body)) == f"sonnet: HTTP 401: {reason}"


@pytest.mark.feature("release-changelog-refusal-reason")
def test_ask_model_redacts_every_gateway_credential_the_refusal_echoes() -> None:
    access = {"Authorization": "Bearer K7", "Cf-Access-Client-Id": "I5", "Cf-Access-Client-Secret": "S9"}
    echoed = "Bearer K7 from I5 with S9 as sk-live0042 and [sk-live0043] refused"
    body = json.dumps({"error": {"type": "auth_error", "message": echoed}}).encode()
    assert _refused(_refusal(401, body), access) == (
        "sonnet: HTTP 401: litellm auth_error: Bearer [redacted] from [redacted] with [redacted] as [redacted] "
        "and [[redacted]] refused"
    )


@pytest.mark.feature("release-changelog-refusal-reason")
@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (b'{"detail":"denied K\\u0037"}', '{"detail": "denied [redacted]"}'),
        (b'{"detail":["from \\u0049\\u0035"]}', '{"detail": ["from [redacted]"]}'),
        (b'{"detail":"denied S\\u0039"}', '{"detail": "denied [redacted]"}'),
        (b"<p>denied K&#55;</p>", "denied [redacted]"),
        (b"<p>from &#x49;5</p>", "from [redacted]"),
        (b"<p>denied S&#57;</p>", "denied [redacted]"),
        (b'{"detail":"denied S&#57;"}', '{"detail": "denied [redacted]"}'),
        (b'{"detail":"denied K&#92;u0037"}', '{"detail": "denied [redacted]"}'),
        (b'{"detail":"denied K\\u0037', '{"detail":"denied [redacted]'),
        (b"denied S&amp;amp;#57;", "denied [redacted]"),
    ],
    ids=[
        "json-escaped-key",
        "json-escaped-client-id",
        "json-escaped-secret",
        "html-decimal-key",
        "html-hex-client-id",
        "html-decimal-secret",
        "html-reference-in-json",
        "json-escape-behind-an-html-reference",
        "json-escape-in-a-truncated-body",
        "three-encodings-deep",
    ],
)
def test_ask_model_redacts_encoded_echoes_of_every_gateway_credential(body: bytes, reason: str) -> None:
    access = {"Authorization": "Bearer K7", "Cf-Access-Client-Id": "I5", "Cf-Access-Client-Secret": "S9"}
    assert _refused(_refusal(401, body), access) == f"sonnet: HTTP 401: {reason}"


@pytest.mark.feature("release-changelog-refusal-reason")
def test_ask_model_keeps_the_bare_status_when_the_refusal_never_settles() -> None:
    access = {"Authorization": "Bearer K7", "Cf-Access-Client-Id": "I5", "Cf-Access-Client-Secret": "S9"}
    assert _refused(_refusal(401, b"denied S&amp;amp;amp;#57;"), access) == "sonnet: HTTP 401"


@pytest.mark.feature("release-changelog-refusal-reason")
@pytest.mark.parametrize("echoed", [b"S9ab", b"sk-live0042"], ids=["access-secret", "key-name"])
def test_ask_model_redacts_a_credential_before_it_cuts_the_reason(echoed: bytes) -> None:
    access = {"Authorization": "Bearer K7", "Cf-Access-Client-Id": "I5", "Cf-Access-Client-Secret": "S9ab"}
    reason = _refused(_refusal(502, b"x" * 296 + b" " + echoed + b" refused"), access)
    assert reason == "sonnet: HTTP 502: " + "x" * 296 + " [re"


@pytest.mark.feature("release-changelog-refusal-reason")
def test_ask_model_redacts_no_empty_credential() -> None:
    access = {"Authorization": "Bearer ", "Cf-Access-Client-Id": "", "Cf-Access-Client-Secret": ""}
    assert _refused(_refusal(401, b"refused"), access) == "sonnet: HTTP 401: refused"


@pytest.mark.feature("release-changelog-refusal-reason")
def test_ask_model_bounds_a_long_refusal_to_one_line() -> None:
    reason = _refused(_refusal(502, b"upstream\n  connect error " + b"x" * 5000))
    assert reason.startswith("sonnet: HTTP 502: upstream connect error x")
    assert "\n" not in reason
    assert len(reason) == len("sonnet: HTTP 502: ") + 300


@pytest.mark.feature("release-changelog-refusal-reason")
@pytest.mark.parametrize(
    ("body", "headers"),
    [(b"", None), (b"  \n ", None), (b"", {"cf-ray": "example-FRA"}), (b"  \n ", {"cf-ray": "example-FRA"})],
    ids=["empty", "blank", "empty-with-ray", "blank-with-ray"],
)
def test_ask_model_keeps_the_bare_status_when_the_refusal_says_nothing(
    body: bytes, headers: dict[str, str] | None
) -> None:
    assert _refused(_refusal(500, body, headers)) == "sonnet: HTTP 500"


@pytest.mark.feature("release-changelog-refusal-reason")
@pytest.mark.parametrize(
    ("failure", "ray"),
    [
        (OSError("connection reset"), ""),
        (IncompleteRead(b"partial"), ""),
        (OSError("connection reset"), "example-FRA"),
        (IncompleteRead(b"partial"), "example-FRA"),
    ],
    ids=["os-error", "incomplete-read", "os-error-with-ray", "incomplete-read-with-ray"],
)
def test_ask_model_keeps_the_status_when_the_refusal_body_cannot_be_read(failure: Exception, ray: str) -> None:
    headers = Message()
    if ray:
        headers["cf-ray"] = ray
    assert _refused(HTTPError("u", 502, "no", headers, _UnreadableBody(failure))) == "sonnet: HTTP 502"


def test_render_release_names_date_hash_pull_request_and_author():
    entries = [
        (_change(8338, author="bot"), "Explains it."),
        (_change(None, sha="b" * 40, title="Fix", author="Ann"), "Other."),
    ]
    assert rc.render_release("v1.2.3", "2026-10-28", entries) == (
        "## v1.2.3 · 2026-10-28\n\n"
        "### 2026-10-28 · aaaaaaaaaaaa · #8338 · @bot\n\n**Do it**\n\nExplains it.\n\n"
        "### 2026-10-28 · bbbbbbbbbbbb · direct commit · @Ann\n\n**Fix**\n\nOther.\n"
    )


def test_render_release_without_changes_says_so():
    assert rc.render_release("v1.2.3", "2026-10-28", []) == "## v1.2.3 · 2026-10-28\n\nNo merged changes.\n"


V1, V2, V10 = "## v1.0.1 · d\n\nx\n", "## v1.0.2 · e\n\ny\n", "## v1.0.10 · f\n\nz\n"
HEAD = f"{rc.TITLE}\n\n{rc.INTRO}\n\n"


def test_insert_release_starts_a_new_changelog():
    assert rc.insert_release("", V1) == HEAD + V1


def test_insert_release_orders_releases_newest_version_first_whatever_the_arrival_order():
    assert rc.insert_release(rc.insert_release(HEAD + V1, V10), V2) == HEAD + V10 + "\n" + V2 + "\n" + V1


def test_insert_release_keeps_a_release_already_written():
    existing = HEAD + V2 + "\n" + V1
    assert rc.insert_release(existing, "## v1.0.1 · d\n\nchanged\n") == existing


def test_version_reads_the_numbers_of_a_stable_tag():
    assert rc.version("v2.17.438") == (2, 17, 438)


def test_gh_graphql_runs_the_query_through_gh(monkeypatch):
    seen = []
    monkeypatch.setattr(
        rc, "run", lambda *command, check: seen.append((command, check)) or '{"data": {"repository": {}}}'
    )
    assert rc.gh_graphql("{ q }") == {"repository": {}}
    assert seen == [(("gh", "api", "graphql", "-f", "query={ q }"), False)]


def test_gh_graphql_accepts_numbers_github_cannot_resolve(monkeypatch):
    answer = {"data": {"repository": {"p2": None}}, "errors": [{"type": "NOT_FOUND", "message": "x"}]}
    monkeypatch.setattr(rc, "run", lambda *command, check: json.dumps(answer))
    assert rc.gh_graphql("{ q }") == {"repository": {"p2": None}}


def test_gh_graphql_refuses_any_other_error(monkeypatch):
    answer = {"data": None, "errors": [{"type": "NOT_FOUND"}, {"type": "RATE_LIMITED"}]}
    monkeypatch.setattr(rc, "run", lambda *command, check: json.dumps(answer))
    with pytest.raises(RuntimeError, match="^GraphQL errors: .*RATE_LIMITED"):
        rc.gh_graphql("{ q }")


def test_run_returns_the_output_of_a_failing_command_when_unchecked(repo):
    assert rc.run("git", "rev-parse", "--verify", "--quiet", "no-such-ref", check=False) == ""
    assert rc.run("git", "symbolic-ref", "--short", "HEAD", check=False) == "dev\n"


@pytest.mark.parametrize("argv", [[], ["explain", "v1"], ["insert", "section"], ["other", "a", "b"]])
def test_main_refuses_incomplete_commands(argv):
    with pytest.raises(SystemExit):
        rc.main(argv)


def test_main_insert_writes_the_section_into_the_changelog(tmp_path):
    section, changelog = tmp_path / "section.md", tmp_path / "RELEASES.md"
    section.write_text(V2)
    changelog.write_text(HEAD + V1)
    assert rc.main(["insert", str(section), str(changelog)]) == 0
    assert changelog.read_text() == HEAD + V2 + "\n" + V1


def _edited_notes(tmp_path: Path, notes: str, section: str) -> str:
    workflow = yaml.safe_load((Path(__file__).parents[1] / ".github/workflows/changelog.yml").read_text())
    job = workflow["jobs"]["changelog"]
    assert job["steps"][0]["with"]["fetch-depth"] == 0
    step = next(step for step in job["steps"] if step.get("name") == "Add the explanations to the release notes")
    (tmp_path / "scripts").symlink_to(Path(rc.__file__).parent)
    (tmp_path / "section.md").write_text(section)
    (tmp_path / "body.md").write_text(notes)
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "python").symlink_to(sys.executable)
    gh = tools / "gh"
    gh.write_text(
        '#!/bin/bash\nset -euo pipefail\nif [[ "$2" == view ]]; then cat body.md; else cp "${@: -1}" edited.md; fi\n'
    )
    gh.chmod(0o755)
    env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path), "TAG": "v1.0.2"}
    env["GITHUB_REPOSITORY"] = "org/repo"
    subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, env=env, check=True, timeout=60)
    return (tmp_path / "edited.md").read_text()


@pytest.mark.feature("release-notes-explanations-fit-limit")
def test_explanations_that_fit_are_added_to_the_release_notes_unchanged(repo: Path) -> None:
    _promote(repo, _commit(repo, "Base (#1)"), "v1.0.1")
    section = rc.render_release("v1.0.2", "2026-10-28", [(_change(9), "New."), (_change(8), "Old.")])
    notes = "## Changelog\n\n### Fixed\n\n- a fix\n\n\n**Full Changelog**: x\n"
    assert _edited_notes(repo, notes, section) == (
        notes + "\n## Change explanations\n\n" + section.removeprefix("## v1.0.2 · 2026-10-28\n")
    )


@pytest.mark.feature("release-notes-explanations-fit-limit")
def test_explanations_over_the_github_limit_keep_the_newest_whole_and_count_the_rest(repo: Path) -> None:
    _promote(repo, _commit(repo, "Base (#1)"), "v1.0.1")
    entries = [(_change(number), f"{number} {'x' * 300}") for number in range(1600, 1000, -1)]
    notes = "## Changelog\n\n### Security\n\n- a repair\n\n"

    edited = _edited_notes(repo, notes, rc.render_release("v1.0.2", "2026-10-28", entries))

    kept = edited.count("\n### 2026-10-28 ")
    whole = rc.render_release("v1.0.2", "2026-10-28", entries[:kept]).removeprefix("## v1.0.2 · 2026-10-28\n")
    assert 0 < kept < 600
    assert 124_000 < len(edited) <= 125_000
    assert edited == (
        f"{notes}\n## Change explanations\n\n{whole}\n"
        f"{600 - kept} older entries were left out to fit the size GitHub accepts; "
        "[every entry of this release](https://github.com/org/repo/compare/v1.0.1...v1.0.2)"
        " stands in RELEASES.md on the changelog branch.\n"
    )


@pytest.mark.feature("release-notes-explanations-fit-limit")
def test_release_notes_with_no_room_for_an_explanation_stay_as_they_are(repo: Path) -> None:
    _promote(repo, _commit(repo, "Base (#1)"), "v1.0.1")
    notes = f"## Changelog\n\n### Fixed\n\n- {'x' * 124_900}\n"
    assert _edited_notes(repo, notes, rc.render_release("v1.0.2", "2026-10-28", [(_change(), "New.")])) == notes


def _explain(monkeypatch, tmp_path, tag, pulls):
    asked = []

    def opener(request, timeout):
        headers = [
            request.get_header(name) for name in ("Authorization", "Cf-access-client-id", "Cf-access-client-secret")
        ]
        asked.append((request.full_url, *headers, json.loads(request.data)["model"]))
        return _Response(json.dumps({"choices": [{"message": {"content": _words(22)}}]}).encode())

    monkeypatch.setattr(rc, "urlopen", opener)
    monkeypatch.setattr(rc, "gh_graphql", lambda query: {"repository": pulls})
    monkeypatch.setenv(rc.KEY_VAR, "k2")
    monkeypatch.setenv("CF_ACCESS_CLIENT_ID", "id2")
    monkeypatch.setenv("CF_ACCESS_CLIENT_SECRET", "s2")
    monkeypatch.delenv(rc.URL_VAR, raising=False)
    monkeypatch.setenv(rc.MODEL_VAR, "")
    monkeypatch.setenv("GITHUB_REPOSITORY", "org/repo")
    section = tmp_path / "section.md"
    assert rc.main(["explain", tag, str(section)]) == 0
    return section.read_text(), asked


def test_main_explain_writes_the_section_for_a_tag(repo, monkeypatch, tmp_path):
    _promote(repo, _commit(repo, "Base (#1)"), "v1.0.1")
    graded = _commit(repo, "Add the changelog (#5)", "g")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-10-28T10:00:00Z")
    _promote(repo, graded, "v1.0.2")
    section, asked = _explain(monkeypatch, tmp_path, "v1.0.2", {"p5": {"author": {"login": "dev"}, "body": "b"}})
    assert section == (
        f"## v1.0.2 · 2026-10-28\n\n### 2026-10-27 · {graded[:12]} · #5 · @dev\n\n"
        f"**Add the changelog**\n\n{_words(22)}\n"
    )
    assert asked == [(rc.DEFAULT_URL + "/v1/chat/completions", "Bearer k2", "id2", "s2", "claude-sonnet-5-worker-000")]


def test_main_explain_refuses_a_tag_that_is_not_a_stable_release(repo, monkeypatch, tmp_path):
    _promote(repo, _commit(repo, "Start (#1)"), "v1.0.1")
    _git(repo, "tag", "latest", "v1.0.1")
    with pytest.raises(ValueError, match="^latest is not a stable release tag$"):
        _explain(monkeypatch, tmp_path, "latest", {})


def test_main_explain_covers_the_whole_history_for_the_first_release(repo, monkeypatch, tmp_path):
    graded = _commit(repo, "Start (#1)")
    _promote(repo, graded, "v1.0.1")
    section, asked = _explain(monkeypatch, tmp_path, "v1.0.1", {"p1": {"author": {"login": "a"}, "body": ""}})
    assert section.startswith(f"## v1.0.1 · 2026-10-27\n\n### 2026-10-27 · {graded[:12]} · #1 · @a\n")
    assert len(asked) == 1


@pytest.mark.feature("changelog-explain-handoff")
def test_hosted_explain_section_keeps_its_artifact_paths_and_access_secrets() -> None:
    workflow = yaml.safe_load((Path(__file__).parents[1] / ".github/workflows/changelog.yml").read_text())
    jobs = workflow["jobs"]
    explain = jobs["explain"]
    changelog = jobs["changelog"]
    assert explain["runs-on"] == "ubuntu-latest"
    assert changelog["needs"] == "explain"
    upload = next(step for step in explain["steps"] if step.get("uses") == "./.github/actions/retry-upload")
    download = next(step for step in changelog["steps"] if step.get("with", {}).get("name") == "changelog-section")
    assert upload["with"]["name"] == download["with"]["name"] == "changelog-section"
    assert upload["with"]["path"] == "${{ runner.temp }}/section.md"
    assert upload["with"]["if-no-files-found"] == "error"
    assert download["with"]["path"] == "${{ runner.temp }}"
    global_settings = {key: value for key, value in workflow.items() if key != "jobs"}
    for secret in ("CF_ACCESS_CLIENT_ID", "CF_ACCESS_CLIENT_SECRET"):
        assert secret not in str(global_settings)
        assert {name for name, job in jobs.items() if secret in str(job)} == {"explain"}
        assert any(step.get("env", {}).get(secret) == "${{ secrets." + secret + " }}" for step in explain["steps"])


@pytest.mark.feature("changelog-explain-handoff")
def test_explained_section_download_uses_retry_with_the_artifact_read_app() -> None:
    workflow = yaml.safe_load((Path(__file__).parents[1] / ".github/workflows/changelog.yml").read_text())
    download = next(
        step
        for step in workflow["jobs"]["changelog"]["steps"]
        if step.get("with", {}).get("name") == "changelog-section"
    )
    assert download["uses"] == "./.github/actions/retry-download"
    assert download["with"]["client-id"] == "${{ secrets.TCC_CI_CLIENT_ID }}"
    assert download["with"]["private-key"] == "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}"


@pytest.mark.feature("changelog-explain-handoff")
@pytest.mark.parametrize(
    "content, expected", [(None, 1), ("", 1), ("## v1.0.1\n\nA change\n", 0)], ids=["missing", "empty", "nonempty"]
)
def test_explained_section_download_verifies_nonempty_content(
    tmp_path: Path, content: str | None, expected: int
) -> None:
    workflow = yaml.safe_load((Path(__file__).parents[1] / ".github/workflows/changelog.yml").read_text())
    download = next(
        step
        for step in workflow["jobs"]["changelog"]["steps"]
        if step.get("with", {}).get("name") == "changelog-section"
    )
    if content is not None:
        (tmp_path / "section.md").write_text(content)
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-c", download["with"]["verify"]],
        env={"RUNNER_TEMP": str(tmp_path)},
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == expected
