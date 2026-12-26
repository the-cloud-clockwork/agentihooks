import time

import pytest

from scripts.gates import first_read

RUN = " " * 60_000
CALL = 'tools.exec_command({cmd: "agentihooks seat brief"'
CANARY = "python3 -c 'import sys; from scripts.profiles.binding import main; sys.exit(main(sys.argv[2]))' --canary 2f93"


@pytest.mark.feature("first-read-long-lines")
@pytest.mark.parametrize(
    "line", [f"{CANARY}; echo {RUN}!", f"{CANARY}{RUN}!"], ids=["spaces-after-echo", "spaces-before-the-echo"]
)
def test_a_long_line_of_spaces_is_refused_as_a_profile_check_at_once(line: str) -> None:
    start = time.process_time()
    assert not first_read._canary(line)  # pyright: ignore[reportPrivateUsage]
    assert time.process_time() - start < 1


@pytest.mark.feature("first-read-long-lines")
@pytest.mark.parametrize(
    "program",
    [f"{CALL}{RUN}!", f"{CALL}}}){RUN}!", f"text({CALL}}})){RUN}!"],
    ids=["in-the-call", "after-the-call", "after-the-text"],
)
def test_a_long_program_of_spaces_is_no_sole_call_and_is_judged_at_once(program: str) -> None:
    start = time.process_time()
    assert first_read.EXEC_PROGRAM.fullmatch(program) is None
    assert time.process_time() - start < 1


@pytest.mark.feature("first-read-long-lines")
@pytest.mark.parametrize(
    ("echo", "passes"),
    [
        ("; echo $?", True),
        ("  ;   echo   exit: $?  ", True),
        (';echo "exit $?"', True),
        ("; echo   ' $?' ", True),
        ("; echo \"exit $?'", False),
        ('; echo "$?', False),
        ("; echo$?", False),
        ("; echo $? now", False),
        ("; echo done", False),
        ("; echo $(id) $?", False),
    ],
)
def test_a_profile_check_passes_with_an_echo_of_its_exit_status_only(echo: str, passes: bool) -> None:
    assert first_read._canary(CANARY + echo) is passes  # pyright: ignore[reportPrivateUsage]


@pytest.mark.feature("first-read-long-lines")
@pytest.mark.parametrize(
    ("program", "sole"),
    [
        (f"{CALL}}})", True),
        (f"const r = await {CALL} , }} ) ; text(r) ; ", True),
        (f"{CALL}, yield_time_ms: 1000 }}) text(r)", True),
        (f" text( {CALL}}} ) ) ; ", True),
        (f"{CALL},, }})", False),
        (f"{CALL}}}) ; ;", False),
        (f"text({CALL}}})) ; text(r)", False),
    ],
)
def test_only_a_sole_call_is_a_program(program: str, sole: bool) -> None:
    assert (first_read.EXEC_PROGRAM.fullmatch(program) is not None) is sole
