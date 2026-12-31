import resource
import sys
import time
import warnings
from pathlib import Path

import pytest

from tests import test_clean_install_version as subject

REAL_RUN = subject._run
WITHOUT_PIP = [False, True]


def _cpu() -> float:
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


@pytest.mark.xdist_group("measure")
def test_measure_environment_alone(tmp_path: Path) -> None:
    rows = []
    for turn in range(5):
        for without in WITHOUT_PIP:
            flags = ["--without-pip"] if without else []
            cpu, wall = _cpu(), time.monotonic()
            REAL_RUN([sys.executable, "-m", "venv", *flags, str(tmp_path / f"{turn}-{without}")])
            rows.append(f"without_pip={without} wall={time.monotonic() - wall:.2f} cpu={_cpu() - cpu:.2f}")
    warnings.warn("MEASURE alone | " + " | ".join(rows), stacklevel=1)


@pytest.mark.network
@pytest.mark.xdist_group("measure")
@pytest.mark.parametrize("without", [False, True, False, True])
@pytest.mark.parametrize(
    "case",
    [
        subject.test_init_from_a_wheel_leaves_that_wheel_on_the_path,
        subject.test_the_server_of_a_clean_wheel_install_answers_over_http,
    ],
)
def test_measure_whole_test(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case, without: bool) -> None:
    rows = []

    def timed(cmd, **kwargs):
        is_venv = cmd[1:3] == ["-m", "venv"]
        if is_venv and without:
            cmd = [*cmd[:3], "--without-pip", *cmd[3:]]
        wall = time.monotonic()
        try:
            return REAL_RUN(cmd, **kwargs)
        finally:
            rows.append(f"{Path(cmd[0]).name} {str(cmd[1])[:12]} {time.monotonic() - wall:.2f}")

    monkeypatch.setattr(subject, "_run", timed)
    start = time.monotonic()
    case(tmp_path)
    total = time.monotonic() - start
    assert bool(list((tmp_path / "venv").glob("lib/*/site-packages/pip"))) is not without
    warnings.warn(
        f"MEASURE {case.__name__} without_pip={without} total={total:.2f} | " + " | ".join(rows), stacklevel=1
    )
