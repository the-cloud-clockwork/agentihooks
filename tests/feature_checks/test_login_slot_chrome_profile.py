from __future__ import annotations

import pytest

from scripts import master_login_profiles
from scripts.feature_checks import login_slot_chrome_profile


@pytest.mark.feature("login-slot-chrome-profile")
def test_fresh_check_uses_only_synthetic_profiles() -> None:
    assert login_slot_chrome_profile.checked()


@pytest.mark.feature("login-slot-chrome-profile")
def test_fresh_check_detects_a_missing_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*args: object, **kwargs: object) -> None:
        raise master_login_profiles.ProfileRefused("missing")

    monkeypatch.setattr(master_login_profiles, "bound", missing)
    assert not login_slot_chrome_profile.checked()
