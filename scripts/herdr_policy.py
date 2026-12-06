import hashlib
import json
import subprocess
import tomllib
from pathlib import Path
from typing import Any, cast


def load() -> dict[str, Any]:
    return json.loads((Path(__file__).parent / "packaging" / "herdr.json").read_text())


def fingerprint(config: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(config, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def settings(config: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in config.items():
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict) and value:
            result.update(settings(cast(dict[str, Any], value), name))
        else:
            result[name] = value
    return result


def check(exe: str | None, path: Path) -> int:
    policy = load()
    expected = policy["artifact"]["version_output"]
    print(f"expected.version={expected}")
    print(f"expected.config={fingerprint(policy['config'])}")
    failed = False
    if exe is None:
        print("version=missing")
        failed = True
    else:
        try:
            probe = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=15)
            observed = probe.stdout.strip()
            print(f"version={observed}")
            failed = probe.returncode != 0 or observed != expected
        except (OSError, subprocess.SubprocessError):
            print("version=unavailable")
            failed = True
    try:
        config = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError):
        print("config=missing-or-invalid")
        return 1
    print(f"config={fingerprint(config)}")
    wanted, actual = settings(policy["config"]), settings(config)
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
