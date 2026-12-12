import pytest


@pytest.fixture(autouse=True)
def isolated_launch_capacity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scripts.launch_admission.check", lambda *args, **kwargs: None)
