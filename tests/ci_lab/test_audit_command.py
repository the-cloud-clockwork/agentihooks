from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from scripts.ci_lab import __main__ as cli
from scripts.ci_lab import audit_command


@pytest.mark.feature("lab-production-promotion-audit")
def test_the_lab_command_dispatches_the_production_promotion_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Sequence[str], Mapping[str, str]]] = []

    def run(argv: Sequence[str], environ: Mapping[str, str]) -> int:
        calls.append((argv, environ))
        return 17

    monkeypatch.setattr(audit_command, "main", run)
    assert cli.main(["audit", "--head", "dev-head", "--run", "source-run"], {"MARK": "audit"}) == 17
    assert calls == [(["--head", "dev-head", "--run", "source-run"], {"MARK": "audit"})]


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize("timeout", ["0", "-1", "nan", "inf"])
def test_command_refuses_unbounded_or_nonpositive_timeout(timeout: str) -> None:
    argv = [
        "--head",
        "a" * 40,
        "--run",
        "source",
        "--repo",
        "repo",
        "--ledger",
        "crew",
        "--url",
        "http://lab:8800",
        "--timeout",
        timeout,
    ]
    with pytest.raises(SystemExit) as error:
        audit_command.main(argv, {})
    assert error.value.code == 2


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize("url", ["", "file:///lab", "http://user:password@lab", "https:///missing"])
def test_command_refuses_an_absent_or_credentialed_lab_url(url: str) -> None:
    argv = ["--head", "a" * 40, "--run", "source", "--repo", "repo", "--ledger", "crew", "--url", url]
    with pytest.raises(SystemExit) as error:
        audit_command.main(argv, {})
    assert error.value.code == 2


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize("missing", ["--head", "--run", "--repo", "--ledger"])
def test_required_audit_inputs_fail_before_service_access(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    missing: str,
) -> None:
    def forbidden(*args: object, **kwargs: object) -> audit_command.Runtime:
        pytest.fail("incomplete arguments reached the services")

    monkeypatch.setattr(audit_command, "build", forbidden)
    pairs = {"--head": "head", "--run": "run", "--repo": "repo", "--ledger": "crew"}
    argv = [value for flag, argument in pairs.items() if flag != missing for value in (flag, argument)]
    with pytest.raises(SystemExit) as error:
        audit_command.main([*argv, "--url", "https://lab"], {})
    assert error.value.code == 2
    assert capsys.readouterr().err.splitlines()[-1] == (
        f"python -m scripts.ci_lab audit: error: the following arguments are required: {missing}"
    )


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize(
    "flag,value,message",
    [
        ("--url", "http://user@lab", "--url or CI_LAB_URL must name the lab without credentials"),
        ("--url", "http://:placeholder@lab", "--url or CI_LAB_URL must name the lab without credentials"),
        ("--timeout", "nan", "--timeout must be positive"),
        ("--timeout", "0", "--timeout must be positive"),
    ],
)
def test_invalid_audit_inputs_explain_the_required_correction(
    capsys: pytest.CaptureFixture[str],
    flag: str,
    value: str,
    message: str,
) -> None:
    argv = ["--head", "head", "--run", "run", "--repo", "repo", "--ledger", "crew", "--url", "https://lab"]
    with pytest.raises(SystemExit) as error:
        audit_command.main([*argv, flag, value], {})
    assert error.value.code == 2
    assert capsys.readouterr().err.splitlines()[-1] == f"python -m scripts.ci_lab audit: error: {message}"


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize("explicit", [False, True])
def test_configured_url_and_fractional_timeout_reach_the_audit(
    monkeypatch: pytest.MonkeyPatch,
    explicit: bool,
) -> None:
    marker = object()
    environment = {"CI_LAB_URL": "https://configured"}
    wanted = audit_command.Options(
        "head", "run", "repo", "crew", "https://explicit" if explicit else "https://configured", 0.5
    )

    def build(options: audit_command.Options, environ: Mapping[str, str]) -> Any:
        assert options == wanted and environ is environment
        return marker

    def run(options: audit_command.Options, runtime: Any) -> int:
        assert options == wanted and runtime is marker
        return 0

    monkeypatch.setattr(audit_command, "build", build)
    monkeypatch.setattr(audit_command, "run", run)
    argv = ["--head", "head", "--run", "run", "--repo", "repo", "--ledger", "crew", "--timeout", "0.5"]
    if explicit:
        argv += ["--url", "https://explicit"]
    assert audit_command.main(argv, environment) == 0


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize(
    "failure,message",
    [
        (ValueError("audit unavailable"), "audit unavailable"),
        (KeyError("CI_LAB_MINIO_BUCKET"), "audit configuration is missing CI_LAB_MINIO_BUCKET"),
    ],
)
def test_service_errors_return_the_failure_code_and_diagnostic(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: Exception,
    message: str,
) -> None:
    def build(options: audit_command.Options, environ: Mapping[str, str]) -> audit_command.Runtime:
        raise failure

    monkeypatch.setattr(audit_command, "build", build)
    argv = ["--head", "head", "--run", "run", "--repo", "repo", "--ledger", "crew", "--url", "https://lab"]
    assert audit_command.main(argv, {}) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == message + "\n"
