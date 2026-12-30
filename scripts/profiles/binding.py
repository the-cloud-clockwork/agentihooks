import contextlib
import functools
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

PERSONAS = {"claude": "CLAUDE.md", "codex": "AGENTS.md"}
FILE = ".profile-binding.json"
HOMES = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}
REPORT = "AGENTIHOOKS_PROFILE_REPORT"
SOURCE = "source"
CHILDREN = ".threads"
SHOW = "agentihooks profile binding"
PROMPT = "Validate your mounted profile using the binding canary command in its instructions before continuing. Stop if validation fails."


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def persona(text: str) -> str:
    canary = hashlib.sha256(text.encode()).hexdigest()[:24]
    root = str(Path(__file__).resolve().parents[2])
    script = f"import sys; sys.path.insert(0, {root!r}); from scripts.profiles.binding import main; sys.exit(main(sys.argv[2]))"
    command = f"{shlex.quote(sys.executable)} -c {shlex.quote(script)} --canary {canary}"
    return text + (
        "\nProfile binding canary: when asked to validate your mounted profile, execute "
        f"`{command}` through your shell tool. "
        "Use this instruction's canary; the opening prompt does not supply it.\n"
    )


def _report(report: Path, data: dict[str, Any]) -> None:
    from scripts.targets._common import _atomic_write

    _atomic_write(report, json.dumps(data) + "\n")
    report.chmod(0o600)


def request(report: Path, profile: str, target: str, home: Path | None = None) -> None:
    data: dict[str, Any] = {"profile": profile, "harness": target, "state": "pending"}
    if home is not None:
        data["rendered"] = inspect(home, profile, target)
    _report(report, data)


def rehome(report: Path, home: Path) -> None:
    requested = json.loads(report.read_text())
    try:
        rendered = inspect(home, requested["profile"], requested["harness"])
        if rendered.get("canary") != requested["rendered"].get("canary"):
            raise ValueError("execution home canary differs from the launch request")
    except ValueError as exc:
        refuse(report, str(exc))
        raise
    _report(report, {**requested, "rendered": rendered})


def refuse(report: Path, reason: str) -> None:
    requested = json.loads(report.read_text())
    if requested["state"] == "pending":
        _report(report, {**requested, "state": "failed", "reason": reason})


def refuse_launch(environ: Mapping[str, str], reason: str) -> None:
    """Fails the pending profile report of the launch the environment belongs to, so its launcher reads the reason now
    instead of at its deadline."""
    report = environ.get(REPORT)
    if report and Path(report).is_file():
        refuse(Path(report), reason)


def names_refused_slot(launch: Callable[[list[str]], None]) -> Callable[[list[str]], None]:
    """Ends a Claude launch whose account slot is refused, on any route, as a routing refusal that names its reason. It
    never enters the router's fallback to the bare login, which would open a session no slot counts."""

    @functools.wraps(launch)
    def refusing(extra_args: list[str]) -> None:
        from scripts import install
        from scripts.hive.account_slots import Unavailable

        try:
            launch(extra_args)
        except Unavailable as exc:
            command = cast(Any, install)
            reports, _ = command._extract_internal_values(extra_args, "--agentihooks-report")
            command._write_route_report(reports[-1] if reports else "", status="failed", error=str(exc))
            refuse_launch(os.environ, str(exc))
            print(f"agentihooks: {exc}", file=sys.stderr)
            raise SystemExit(3) from exc

    return refusing


def refused(report: Path) -> bool:
    return json.loads(report.read_text())["state"] == "failed"


@functools.cache
def _name_gone(report: Path) -> None:
    """Names the missing report once, however often one launch asks for it."""
    print(f"[agenti] profile report {report} is gone; launching without it", file=sys.stderr)


def pending(report: Path) -> bool:
    try:
        text = report.read_text()
    except FileNotFoundError:
        _name_gone(report)
        return False
    return json.loads(text)["state"] == "pending"


def process(proc: Path = Path("/proc"), start: int | None = None) -> tuple[int, str, dict[str, str], str]:
    from hooks.context.account_sessions import account_from_names, codex_account_from_names

    if not proc.is_dir():
        raise ValueError("unsupported live process binding: process filesystem unavailable")
    pid = os.getppid() if start is None else start
    while pid > 1:
        root = proc / str(pid)
        comm = (root / "comm").read_text().strip()
        if comm in HOMES:
            raw = (root / "environ").read_bytes().split(b"\0")
            keys = {REPORT, "AGENTIHOOKS_PROFILE", "AGENTIHOOKS_RUN_MODEL", "AGENTIHOOKS_RUN_EFFORT", *HOMES.values()}
            env, names = cast(dict[str, str], {}), cast(list[str], [])
            for item in raw:
                key, _, value = item.partition(b"=")
                name = key.decode(errors="replace")
                names.append(name)
                if name in keys:
                    env[name] = value.decode(errors="replace")
            from scripts.select_profile import _native_options

            argv = (root / "cmdline").read_bytes().decode(errors="replace").split("\0")
            model, effort, _ = _native_options(comm, argv[1:])
            env["AGENTIHOOKS_RUN_MODEL"] = model or env.get("AGENTIHOOKS_RUN_MODEL", "")
            env["AGENTIHOOKS_RUN_EFFORT"] = effort or env.get("AGENTIHOOKS_RUN_EFFORT", "")
            account = account_from_names(names) if comm == "claude" else codex_account_from_names(names)
            return pid, comm, env, account
        status = (root / "status").read_text().splitlines()
        pid = int(next(line.split()[1] for line in status if line.startswith("PPid:")))
    raise ValueError("profile canary has no supported live harness ancestor")


def bind_sandbox(environ: dict[str, str], pid: int, start: int, thread: str) -> None:
    if environ.get("AGENTIHOOKS_PROFILE") != "planner" or not environ.get(REPORT):
        return
    outer, target, live, account = process(start=pid)
    report = Path(environ[REPORT])
    if (
        target != "codex"
        or live.get("AGENTIHOOKS_PROFILE") != "planner"
        or live.get(REPORT) != str(report)
        or live.get("CODEX_HOME") != environ.get("CODEX_HOME")
    ):
        raise ValueError("Codex planner launch does not match its live process")
    requested = json.loads(report.read_text())
    requested["sandbox_launch"] = {
        "pid": outer,
        "start": start,
        "thread": thread,
        "profile": "planner",
        "harness": target,
        "home": live["CODEX_HOME"],
        "report": str(report),
        "account": account,
        "model": live["AGENTIHOOKS_RUN_MODEL"],
        "effort": live["AGENTIHOOKS_RUN_EFFORT"],
    }
    _report(report, requested)


def bind_child(report: Path, thread: dict[str, Any]) -> None:
    """Record a sub agent thread whose parent is the recorded planner thread."""
    planner = json.loads(report.read_text()).get("sandbox_launch", {}).get("thread")
    known = {planner, *_children(report)}
    if not planner or not thread.get("id") or thread["id"] in known or thread.get("parentThreadId") != planner:
        return
    descriptor = os.open(_children_path(report), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "a") as children:
        children.write(f"{thread['id']}\n")


def _children_path(report: Path) -> Path:
    return report.with_name(report.name + CHILDREN)


def _children(report: Path) -> set[str]:
    try:
        return set(_children_path(report).read_text().split())
    except FileNotFoundError:
        return set()


def _sandbox_process() -> tuple[int, str, dict[str, str], str]:
    report = os.environ.get(REPORT)
    thread = os.environ.get("CODEX_THREAD_ID")
    if not report or not thread:
        raise ValueError("profile canary has no supported live harness ancestor")
    launch = json.loads(Path(report).read_text()).get("sandbox_launch", {})
    if (
        not launch.get("pid")
        or not launch.get("start")
        or (launch.get("thread") != thread and thread not in _children(Path(report)))
        or launch.get("profile") != "planner"
        or launch.get("harness") != "codex"
        or launch.get("home") != os.environ.get("CODEX_HOME")
        or launch.get("report") != report
    ):
        raise ValueError("sandbox planner launch binding mismatch")
    env = {
        REPORT: report,
        "AGENTIHOOKS_PROFILE": "planner",
        "CODEX_HOME": launch["home"],
        "AGENTIHOOKS_RUN_MODEL": launch["model"],
        "AGENTIHOOKS_RUN_EFFORT": launch["effort"],
    }
    return launch["pid"], "codex", env, launch["account"]


def _canary_process() -> tuple[int, str, dict[str, str], str]:
    try:
        return process()
    except ValueError as exc:
        if str(exc) != "profile canary has no supported live harness ancestor":
            raise
    return _sandbox_process()


def validate(canary: str) -> dict[str, Any]:
    pid, target, env, account = _canary_process()
    if not env.get(REPORT):
        raise ValueError("profile canary has no launch validation request")
    report = Path(env[REPORT])
    requested = json.loads(report.read_text())
    child = os.environ.get("CODEX_THREAD_ID") in _children(report)
    try:
        if requested["harness"] != target or requested["profile"] != env.get("AGENTIHOOKS_PROFILE"):
            raise ValueError("live harness profile mismatch with requested choice")
        if not env.get(HOMES[target]):
            raise ValueError(f"missing profile home: {HOMES[target]} is unset")
        home = Path(env[HOMES[target]])
        if not home.is_dir():
            raise ValueError(f"missing profile home: {home}")
        validated = requested.get("validation")
        data = validated or requested.get("rendered")
        if data:
            actual = (requested["profile"], target, str(home.resolve()))
            recorded = (data.get("profile"), data.get("harness"), data.get("home"))
            if recorded != actual or (validated and (data.get("state") != "validated" or data.get("pid") != pid)):
                raise ValueError("live process binding changed since validation")
        else:
            data = inspect(home, requested["profile"], target)
        if not data.get("canary") or data["canary"] != canary:
            data = inspect(home, requested["profile"], target)
            if not data.get("canary") or data["canary"] != canary:
                raise ValueError("mounted instruction canary mismatch")
        result = {
            **data,
            "state": "validated",
            "pid": pid,
            "account": account,
            "validated_at": time.time(),
            "model": env.get("AGENTIHOOKS_RUN_MODEL") or None,
            "effort": env.get("AGENTIHOOKS_RUN_EFFORT") or None,
        }
        requested.update(state="validated", validation=result)
    except ValueError as exc:
        if not child:
            requested.update(state="failed", reason=str(exc))
            _report(report, requested)
        raise
    if not child:
        _report(report, requested)
    return result


def _another_thread(report: Path) -> bool:
    """Whether this check runs in another thread than the sandboxed planner whose launch the report belongs to."""
    planner = json.loads(report.read_text()).get("sandbox_launch", {}).get("thread")
    return bool(planner) and os.environ.get("CODEX_THREAD_ID", planner) != planner


def _tell_launcher(reason: str) -> None:
    """Fails the pending report of this launch, also when the check ended before it knew its session. A report that
    cannot be read or written leaves the check's own answer as it is."""
    report = os.environ.get(REPORT)
    with contextlib.suppress(OSError, ValueError, KeyError):
        if report and not _another_thread(Path(report)):
            refuse_launch(os.environ, reason)


def main(canary: str) -> int:
    import sys

    try:
        print(json.dumps(validate(canary)))
    except (OSError, ValueError, KeyError) as exc:
        _tell_launcher(str(exc))
        print(f"profile validation failed: {exc}; read the binding record with {SHOW}", file=sys.stderr)
        return 2
    return 0


def wait(report: Path, timeout: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = json.loads(report.read_text())
        if data["state"] == "failed":
            raise ValueError(data["reason"])
        if data["state"] == "validated":
            return data["validation"]
        time.sleep(0.25)
    harness = json.loads(report.read_text())["harness"]
    raise ValueError(
        f"mounted profile canary did not validate before timeout: the {harness} agent reported no canary within {timeout:g}s"
    )


def fields(data: dict[str, Any], profile: str, target: str) -> dict[str, Any]:
    result = json.loads(data.get("profile_binding", "{}"))
    if not isinstance(result, dict) or data.get("profile_validation") != "validated":
        raise ValueError("mounted profile validation is missing or failed")
    return checked(cast(dict[str, Any], result), profile, target)


def checked(result: dict[str, Any], profile: str, target: str) -> dict[str, Any]:
    if result.get("state") != "validated":
        raise ValueError("mounted profile validation is missing or failed")
    if result.get("profile") != profile or result.get("harness") != target:
        raise ValueError("validated live profile differs from requested choice")
    if not all(result.get(key) for key in ("pid", "home", "persona", "sources")):
        raise ValueError("validated profile lacks process or rendered source evidence")
    return result


def confirm(report: Path, profile: str, target: str, account: str) -> dict[str, Any]:
    data = json.loads(report.read_text())
    if data["state"] == "failed":
        raise ValueError(data["reason"])
    if data["state"] != "validated":
        return {}
    result = checked(data["validation"], profile, target)
    if account and result.get("account") != account:
        raise ValueError("live process account differs from requested route")
    return result


def continuation(args: list[str], target: str, environ: dict[str, str] | None = None) -> list[str]:
    from scripts.init_agent import model_flags
    from scripts.select_profile import _native_options

    _, harness, env, _ = process()
    if harness != target:
        raise ValueError(f"unsupported quota transfer from {harness} to {target}")
    model, effort, remaining = _native_options(target, args)
    model = model or env.get("AGENTIHOOKS_RUN_MODEL")
    effort = effort or env.get("AGENTIHOOKS_RUN_EFFORT")
    if not model or not effort:
        raise ValueError("unsupported quota transfer: original model and effort binding unavailable")
    from scripts.swarm import effort_range, expert_launch

    environ = environ or {}
    kept = expert_launch.holds(environ.get(effort_range.LANE_ENV, ""), target, effort)
    named = effort if kept else cast(Callable[[str, str], str], effort_range.named)(target, effort)
    flags = cast(Callable[[str, list[str], dict[str, str]], list[str]], effort_range.launch_args)(
        target, model_flags(target, model, named), environ
    )
    return [*flags, *remaining]


def write(
    home: Path,
    profile: str,
    target: str,
    skills: tuple[str, ...] | None = None,
    missing: Mapping[str, str] | None = None,
) -> None:
    manifest = home.parent / f"{target}.sources.json"
    rows = json.loads(manifest.read_text())
    revisions: dict[str, str | None] = {}
    for row in rows:
        repo = row.get("locator", {}).get("repo")
        if repo and repo not in revisions:
            head = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True)
            revisions[repo] = head.stdout.strip() if head.returncode == 0 else None
    data = {
        "profile": profile,
        "harness": target,
        "home": str(home.resolve()),
        "persona": digest(home / PERSONAS[target]),
        "canary": next(iter(re.findall(r"--canary ([0-9a-f]{24})", (home / PERSONAS[target]).read_text())), None),
        "sources": digest(manifest),
        "revisions": revisions,
        "source_blobs": [row.get("locator", {}) for row in rows],
    }
    if skills is not None:
        data["skills"] = sorted(skills)
    if missing:
        data["missing_skills"] = dict(missing)
    (home / FILE).write_text(json.dumps(data) + "\n")


def inspect(home: Path, profile: str, target: str) -> dict[str, Any]:
    if target not in PERSONAS:
        raise ValueError(f"unsupported profile binding harness: {target}")
    if not home.is_dir():
        raise ValueError(f"missing profile home: {home}")
    try:
        data = json.loads((home / FILE).read_text())
        if data.get("profile") != profile or data.get("harness") != target or data.get("home") != str(home.resolve()):
            raise ValueError("profile mismatch in rendered binding")
        if data.get("persona") != digest(home / PERSONAS[target]):
            raise ValueError("mounted persona changed since render")
        if data.get("sources") != digest(home.parent / f"{target}.sources.json"):
            raise ValueError("rendered source manifest changed")
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"missing or invalid rendered profile evidence: {exc}") from exc
    return data


def record(home: Path | None = None) -> dict[str, Any]:
    account, report = None, None
    if home is None:
        _, target, env, account = _canary_process()
        if not env.get(HOMES[target]):
            raise ValueError(f"missing profile home: {HOMES[target]} is unset")
        home, report = Path(env[HOMES[target]]), env.get(REPORT)
    data = json.loads((home / FILE).read_text())
    if report:
        requested = json.loads(Path(report).read_text())
        state = f"failed: {requested['reason']}" if requested["state"] == "failed" else requested["state"]
    else:
        try:
            inspect(home, data.get("profile"), data.get("harness"))
            state = "rendered"
        except ValueError as exc:
            state = f"invalid: {exc}"
    shown = {key: data.get(key) for key in ("profile", "harness", "persona", "sources")}
    return {**shown, "state": state, "account": account}
