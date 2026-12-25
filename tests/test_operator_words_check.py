"""The fresh session check that the rules a session has loaded say what the operator meant."""

import json
from pathlib import Path

import pytest

from scripts.swarm import fresh_proof
from tests.test_bundle_digests import digested_home

BEHAVIOR = (
    "- Guards hold: passwords→master; operator/master panes unchanged.\n"
    "- Intent=sentence 2-3; sentence 1=context.\n"
    "- topic-jump→flow, keep threads.\n"
    '| "tell me your 2 cents" | Honest opinion, not summary |\n'
    "K8s+monitor→OTel/Grafana\n"
)
PROTECTIONS = "- An unsure agent asks its master and goes on; the question expert answers for him.\n"


def with_operator_rules(home: Path, behavior: str = BEHAVIOR, protections: str = PROTECTIONS) -> Path:
    """Add both operator rules to the doctrine a home keeps."""
    index = home / "doctrine" / "index.json"
    record = json.loads(index.read_text())
    for name, text in (("rule/operator-behavior", behavior), ("rule/operator-protections", protections)):
        file = f"doctrine/docs/{len(record['docs']):03d}.md"
        (home / file).write_text(text)
        record["docs"].append({"id": name, "group": name, "description": "", "place": "demand", "file": file})
    index.write_text(json.dumps(record))
    return home


@pytest.mark.feature("operator-behavior-words")
@pytest.mark.parametrize(
    ("said", "shortened"),
    [
        ("operator/master panes unchanged", "unchanged"),
        ("sentence 1=context", "not 1"),
        ("flow, keep threads", "flow"),
        ("Honest opinion, not summary", "Opinion only"),
        ("OTel/Grafana", "OTel"),
    ],
)
def test_the_check_fails_once_a_line_of_the_loaded_behavior_rule_lost_its_meaning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, said: str, shortened: str
) -> None:
    for folder, text, expected in (("whole", BEHAVIOR, True), ("short", BEHAVIOR.replace(said, shortened), False)):
        home = with_operator_rules(digested_home(tmp_path / folder, tmp_path / "bundle"), behavior=text)
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
        assert fresh_proof.CHECKS["operator-behavior-words"]() is expected


@pytest.mark.feature("operator-behavior-words")
def test_the_check_fails_on_the_short_swarm_line_and_without_the_rules_or_a_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    short = "- In a swarm nobody tells him something needs him: ask master; the §9 expert answers.\n"
    bundle = tmp_path / "bundle"
    without = digested_home(tmp_path / "without", bundle)
    told = with_operator_rules(digested_home(tmp_path / "short", bundle), protections=short)
    for home in (told, without, tmp_path / "none"):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
        assert fresh_proof.CHECKS["operator-behavior-words"]() is False
