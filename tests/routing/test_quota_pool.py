import pytest

from scripts.routing import quota_pool


@pytest.mark.feature("quota-pool-toggle")
@pytest.mark.parametrize("environ", [{}, {quota_pool.ENV: "true"}, {quota_pool.ENV: "1"}, {quota_pool.ENV: "yes"}])
def test_the_pool_is_on_by_default_and_on_any_other_value(environ: dict[str, str]) -> None:
    assert quota_pool.enabled(environ) is True


@pytest.mark.feature("quota-pool-toggle")
@pytest.mark.parametrize("value", ["false", "FALSE", "0", "no", " false "])
def test_the_pool_is_off_only_on_a_recognised_falsy_value(value: str) -> None:
    assert quota_pool.enabled({quota_pool.ENV: value}) is False
