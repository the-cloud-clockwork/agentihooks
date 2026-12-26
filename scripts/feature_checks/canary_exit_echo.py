"""Live check that the first read gate lets a new session prove its profile when it prints the exit status behind the
check, and still holds any other work beside it, asked of the installed code. It runs no command."""

import re


def passes() -> bool:
    """Whether the profile check passes the gate alone and with its exit status, and not with another command."""
    from scripts.gates import first_read
    from scripts.gates.base import Call, Who
    from scripts.profiles import binding

    found = re.search(r"execute `(.+)` through your shell tool", binding.persona("probe"))
    if found is None:
        return False
    check = found[1]
    seat = Who(name="engineer@1-1", swarm="probe", lane="eng")

    def allowed(tail: str) -> bool:
        call = Call(tool="Bash", tool_input={"command": check + tail}, session="probe")
        return first_read.FirstRead().decide(call, seat, None).allowed

    return [allowed(tail) for tail in ("", '; echo "exit=$?"', '; id; echo "exit=$?"')] == [True, True, False]
