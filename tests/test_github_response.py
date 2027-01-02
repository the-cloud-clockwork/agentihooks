import pytest

from scripts import github_response
from scripts.feature_checks.registered import github_refusal_headers_and_diagnostic_ceiling


@pytest.mark.feature("github-refusal-headers-and-diagnostic-ceiling")
def test_registered_response_and_ceiling_check_passes() -> None:
    assert github_refusal_headers_and_diagnostic_ceiling.check()


@pytest.mark.parametrize("output", ["{}", b"{}", None])
def test_missing_headers_supply_no_quota_authority(output: str | bytes | None) -> None:
    assert github_response.headers(output) == {}
    assert github_response.reset(github_response.headers(output), 1000) is None


def test_header_parsing_preserves_binary_body_and_uses_retry_after() -> None:
    output = b"HTTP/2.0 429 Too Many Requests\r\nRetry-After: 120\r\nX-RateLimit-Remaining: 3\r\n\r\n\xff\x00"
    assert github_response.body(output) == b"\xff\x00"
    assert github_response.reset(github_response.headers(output), 1000) == 1120
