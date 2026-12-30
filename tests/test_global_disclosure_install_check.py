from __future__ import annotations

import pytest

from scripts.swarm import fresh_proof


@pytest.mark.feature("global-disclosure-install")
def test_global_disclosure_install_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS["global-disclosure-install"]() is True


@pytest.mark.feature("global-disclosure-install")
@pytest.mark.parametrize(
    "fault",
    [
        "from scripts.profiles import native; native.switched = lambda dirs: False",
        "from scripts.targets import claude_target; claude_target._install_rule_files = lambda *a, **k: None",
        "from scripts.targets import _common; _common._around_managed = lambda *a: ('', '')",
        "from scripts.targets import codex_target; original = codex_target.write_persona; "
        "codex_target.write_persona = lambda dst, text, head, tail, **kw: original(dst, text, head, tail)",
        "from scripts.targets.codex_target import CodexAdapter; "
        "CodexAdapter._withdraw_limit = lambda self, doc, managed: doc.update(project_doc_max_bytes=65536)",
    ],
    ids=["compiler-off", "path-files-lost", "operator-text-lost", "byte-ceiling-lost", "limit-raised"],
)
def test_global_disclosure_install_check_refuses_removed_behavior(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    from scripts.feature_checks import global_disclosure_install

    monkeypatch.setattr(global_disclosure_install, "PLAY", fault + "\n" + global_disclosure_install.PLAY)
    assert global_disclosure_install.read() is False
