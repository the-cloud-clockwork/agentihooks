import pytest

from scripts.feature_checks import quota_refusal_words
from scripts.swarm.runtime import HerdrRuntime


@pytest.mark.feature("quota-refusal-every-account")
@pytest.mark.parametrize(
    "refusal",
    [
        "no claude account has placeable quota seats: claude warned is at its week quota warning",
        "no claude account has placeable quota seats: claude full has all places taken (3/3)",
        "no claude account has placeable quota seats: claude warned is closed; claude full has all places taken (3/3)",
        "no claude account has placeable quota seats: claude warned is at its week quota warning; claude full is closed",
        "no claude account has placeable quota seats: claude warned is at its week quota warning; claude full has all places taken (2/3)",
        "no claude account has placeable quota seats: claude warned is at its week quota warning; claude full has all places taken (3/3); claude full is closed",
    ],
)
def test_the_refusal_check_rejects_missing_or_wrong_account_reasons(
    monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    check = quota_refusal_words.check
    assert check()
    monkeypatch.setattr(HerdrRuntime, "_quota_refusal", lambda *args: refusal)
    assert not check()
