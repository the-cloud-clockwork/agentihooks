"""A quote stands for the operator only when he typed it: the text of a pasted block never counts as his words."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from hooks.context import operator_words, quarantine
from scripts.swarm_ledger import ledger_relay
from tests.store_double import StoreDouble

ROOT = Path(__file__).resolve().parents[2]
MASTER = "master@a1-1"
QUOTE = "release the correction"
SENTENCE = "Please release the correction on the test rule"
PASTE = f'<pasted_content id="a1">\n{SENTENCE}\n</pasted_content id="a1">'
UNCLOSED = PASTE.partition("\n</pasted")[0]
ONLY_PASTED = {
    "alone": PASTE,
    "before typed words": f"{PASTE}\nread this",
    "after typed words": f"read this\n{PASTE}",
    "between typed words": f"read this\n{PASTE}\nand answer",
    "never closed": f"read this\n{UNCLOSED}",
}
OTHER_PASTE = '<pasted_content id="b2">\nsome log of a build\n</pasted_content id="b2">'
TYPED = {
    "only typed": SENTENCE,
    "before a paste": f"{SENTENCE}\n{OTHER_PASTE}",
    "after a paste": f"{OTHER_PASTE}\n{SENTENCE}",
    "between two pastes": f"{OTHER_PASTE}\n{SENTENCE}\n{OTHER_PASTE}",
    "on the line of the paste": f"look {OTHER_PASTE} and {SENTENCE}",
    "typed and pasted": f"{PASTE}\n{SENTENCE}",
    "pasted after he typed it": f"{SENTENCE}\n{PASTE}",
}


def releases(monkeypatch: pytest.MonkeyPatch, quote: str) -> bool:
    monkeypatch.setattr("hooks.context.ledger_request.find", lambda *_: None)
    environ = {"AGENTIHOOKS_SWARM": "demo", "AGENTIHOOKS_AGENT_NAME": MASTER}
    return quarantine.operator_said("release", quote, environ) == "words"


@pytest.mark.feature("quote-skips-pasted-text")
@pytest.mark.parametrize("said", ONLY_PASTED.values(), ids=ONLY_PASTED.keys())
@pytest.mark.parametrize("quote", [QUOTE, SENTENCE])
def test_a_sentence_only_in_a_paste_is_not_his(monkeypatch: pytest.MonkeyPatch, said: str, quote: str) -> None:
    operator_words.record(MASTER, said)
    assert operator_words.matching(MASTER, quote) == ""
    assert not releases(monkeypatch, quote)
    assert ledger_relay.verified(MASTER, quote) == ""


@pytest.mark.feature("quote-skips-pasted-text")
@pytest.mark.parametrize("said", TYPED.values(), ids=TYPED.keys())
@pytest.mark.parametrize("quote", [QUOTE, SENTENCE])
def test_a_sentence_he_typed_counts_beside_any_paste(monkeypatch: pytest.MonkeyPatch, said: str, quote: str) -> None:
    operator_words.record(MASTER, said)
    assert SENTENCE in operator_words.matching(MASTER, quote)
    assert releases(monkeypatch, quote)
    assert ledger_relay.verified(MASTER, quote.upper()) == quote


@pytest.mark.feature("quote-skips-pasted-text")
def test_typed_words_beside_a_paste_do_not_carry_what_the_paste_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    operator_words.record(MASTER, f"{PASTE}\nread this text first")
    assert operator_words.matching(MASTER, "read this text").strip() == "read this text first"
    assert not releases(monkeypatch, "read this text")


@pytest.mark.feature("quote-skips-pasted-text")
@pytest.mark.parametrize("quote", [QUOTE, SENTENCE])
def test_a_newer_paste_does_not_hide_the_words_he_typed_before(quote: str) -> None:
    operator_words.record(MASTER, SENTENCE, now=100)
    operator_words.record(MASTER, f"{PASTE}\nread this", now=101)
    assert operator_words.matching(MASTER, quote, now=102) == SENTENCE


@pytest.mark.feature("quote-skips-pasted-text")
def test_a_quote_put_together_across_a_paste_is_refused() -> None:
    operator_words.record(MASTER, f"never release\n{OTHER_PASTE}\nthe correction")
    assert operator_words.matching(MASTER, QUOTE) == ""
    assert ledger_relay.verified(MASTER, QUOTE) == ""


@pytest.mark.feature("quote-skips-pasted-text")
def test_a_hosted_server_leaves_the_paste_out_too(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from scripts.events.redis_state import RedisStateStore

    store = RedisStateStore(StoreDouble(), operator_words.BUCKET)
    monkeypatch.setattr(operator_words, "_SHARED", [store])
    operator_words.record(MASTER, SENTENCE, now=100, swarm="demo")
    operator_words.record(MASTER, f"{PASTE}\nread this text", now=101, swarm="demo")
    operator_words.record("master@b2-1", PASTE, now=101, swarm="demo")
    monkeypatch.setattr(operator_words, "_dir", lambda: tmp_path / "hosted")
    assert operator_words.matching(MASTER, QUOTE, now=102) == SENTENCE
    assert operator_words.matching(MASTER, "read this text", now=102).strip() == "read this text"
    assert operator_words.matching("master@b2-1", QUOTE, now=102) == ""


@pytest.mark.feature("quote-skips-pasted-text")
def test_the_recorded_message_stays_whole_and_is_found_by_typed_words_alone() -> None:
    said = f"{PASTE}\nclear that focus now"
    operator_words.record(MASTER, said, now=time.time())
    assert ledger_relay.recorded(MASTER, "clear that focus") == said
    assert ledger_relay.recorded(MASTER, QUOTE) == ""


@pytest.mark.feature("quote-skips-pasted-text")
def test_the_relay_loads_in_a_process_that_set_no_path_for_it() -> None:
    environ = {name: value for name, value in os.environ.items() if name != "PYTHONPATH"}
    probe = [sys.executable, "-c", "from scripts.swarm_ledger import ledger_relay"]
    result = subprocess.run(probe, cwd=ROOT, env=environ, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
