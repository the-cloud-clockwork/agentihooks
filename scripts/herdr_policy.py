import hashlib
import json
import subprocess
import tomllib
from pathlib import Path
from typing import Any, cast


def load() -> dict[str, Any]:
    return json.loads((Path(__file__).parent / "packaging" / "herdr.json").read_text())


def installed_version(exe: str | None) -> str | None:
    if exe is None:
        return None
    try:
        probe = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    return probe.stdout.strip() if probe.returncode == 0 else None


def _fingerprint(config: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(config, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _settings(config: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in config.items():
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict) and value:
            result.update(_settings(cast(dict[str, Any], value), name))
        else:
            result[name] = value
    return result


def check(exe: str | None, path: Path) -> int:
    policy = load()
    expected = policy["artifact"]["version_output"]
    print(f"expected.version={expected}")
    print(f"expected.config={_fingerprint(policy['config'])}")
    observed = installed_version(exe)
    print(f"version={observed if observed is not None else 'unavailable' if exe else 'missing'}")
    failed = observed != expected
    try:
        config = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError):
        print("config=missing-or-invalid")
        return 1
    session = config.get("session")
    if isinstance(session, dict) and isinstance(cast(dict[str, Any], session).get("resume_agents_on_restore"), bool):
        print(f"config.full={_fingerprint(config)}")
        print("override.session.resume_agents_on_restore=preserved")
        del session["resume_agents_on_restore"]
        if not session:
            del config["session"]
    print(f"config={_fingerprint(config)}")
    wanted, actual = _settings(policy["config"]), _settings(config)
    for key in sorted(wanted.keys() | actual.keys()):
        if key not in actual:
            print(f"difference.{key}=missing")
            failed = True
        elif key not in wanted:
            print(f"difference.{key}=additional")
            failed = True
        elif actual[key] != wanted[key] or type(actual[key]) is not type(wanted[key]):
            print(f"difference.{key}=changed")
            failed = True
    return int(failed)
