import io
import json
from pathlib import Path
from urllib.request import Request

import pytest

from scripts import operator_env
from scripts.hive import account_slots

pytestmark = [pytest.mark.unit, pytest.mark.feature("instruction-register-workstation-key")]

KEY = "AGENTIHOOKS_INSTRUCTION_REGISTER_KEY"
BAO = {"OPENBAO_URL": "https://bao.example", "OPENBAO_TOKEN": "test"}


def test_workstation_launch_gets_only_the_referenced_instruction_key(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, float]] = []

    def read(request: Request, timeout: float) -> io.BytesIO:
        seen.append((request.full_url, timeout))
        return io.BytesIO(
            json.dumps({"data": {"data": {"LITELLM_KEY": "instruction-test", "UNRELATED": "held"}}}).encode()
        )

    monkeypatch.setattr("urllib.request.urlopen", read)
    child = account_slots.execute("codex", "account", BAO, lambda active: active)

    assert child == {**BAO, KEY: "instruction-test"}
    assert seen == [("https://bao.example/v1/secret/data/k8s/gateway-tools", 3.0)]
    assert KEY not in BAO


def test_workstation_launch_preserves_an_explicit_instruction_key(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        pytest.fail("An explicit instruction key must not require OpenBao")

    monkeypatch.setattr("urllib.request.urlopen", refuse)
    active = {**BAO, KEY: "caller-test"}
    assert account_slots.execute("claude", "account", active, lambda child: child) == active


def test_workstation_without_openbao_preserves_its_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        pytest.fail("Missing OpenBao settings must not trigger a request")

    monkeypatch.setattr("urllib.request.urlopen", refuse)
    assert account_slots.execute("claude", "account", {"KEEP": "yes"}, lambda child: child) == {"KEEP": "yes"}


def test_hook_environment_loading_stays_network_free(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        pytest.fail("Hook environment loading must not trigger a request")

    monkeypatch.setattr("urllib.request.urlopen", refuse)
    active = {"HOME": str(tmp_path), "AGENTIHOOKS_HOME": str(tmp_path / "state"), **BAO}
    expected = dict(active)
    operator_env.fill(active)
    assert active == expected
