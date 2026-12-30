import hashlib
import json
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlsplit

from scripts.dependency_environment import install_environment
from scripts.tool_deps import call

_SNAPSHOT = """
import hashlib
from importlib.metadata import distributions
import json

found = []
for package in distributions():
    origin = json.loads(package.read_text('direct_url.json') or '{}')
    url = origin.get('url', '')
    if origin.get('dir_info', {}).get('editable') and url.startswith('file://'):
        metadata = '\\0'.join(package.read_text(name) or '' for name in ('METADATA', 'entry_points.txt', 'direct_url.json'))
        found.append({'url': url, 'metadata': hashlib.sha256(metadata.encode()).hexdigest()})
print(json.dumps(found))
"""


def _installed(python: str) -> dict[Path, str]:
    result = subprocess.run(
        [python, "-c", _SNAPSHOT],
        capture_output=True,
        text=True,
        timeout=60,
        cwd="/",
        env=install_environment(),
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "could not read workspace package records")
    rows: list[dict[str, str]] = json.loads(result.stdout)
    return {Path(unquote(urlsplit(row["url"]).path)).resolve(): row["metadata"] for row in rows}


def _fingerprint(repo: Path, metadata: str) -> str:
    return hashlib.sha256((repo / "pyproject.toml").read_bytes() + b"\0" + metadata.encode()).hexdigest()


def refresh(python: str, repos: list[Path], state_file: Path) -> bool:
    try:
        kept: dict[str, str] = json.loads(state_file.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        kept = {}
    installed = _installed(python)
    changed = False
    for repo in dict.fromkeys(path.resolve() for path in repos):
        if repo not in installed or not (repo / "pyproject.toml").is_file():
            continue
        key = f"{Path(python).absolute()}:{repo}"
        if kept.get(key) == _fingerprint(repo, installed[repo]):
            continue
        call(["uv", "pip", "install", "--python", python, "--no-deps", "--reinstall", "--editable", str(repo)])
        kept[key] = _fingerprint(repo, _installed(python)[repo])
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps(kept, sort_keys=True) + "\n")
        changed = True
    return changed
