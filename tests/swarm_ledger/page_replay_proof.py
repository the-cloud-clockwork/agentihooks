import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import TypeAlias

import pytest

JsonValue: TypeAlias = dict[str, "JsonValue"] | list["JsonValue"] | str | int | float | bool | None


def first_difference(base: JsonValue, head: JsonValue, path: str = "$") -> str | None:
    if isinstance(base, dict) and isinstance(head, dict):
        if base.keys() != head.keys():
            return f"{path}: keys {sorted(base)} != {sorted(head)}"
        for key, value in base.items():
            found = first_difference(value, head[key], f"{path}.{key}")
            if found is not None:
                return found
        return None
    if isinstance(base, list) and isinstance(head, list):
        if len(base) != len(head):
            return f"{path}: length {len(base)} != {len(head)}"
        for index, (left, right) in enumerate(zip(base, head, strict=True)):
            found = first_difference(left, right, f"{path}[{index}]")
            if found is not None:
                return found
        return None
    return None if type(base) is type(head) and base == head else f"{path}: {base!r} != {head!r}"


@pytest.mark.parametrize("layout_fault", [False, True])
def test_page_replay_driver_rejects_the_chat_fault(tmp_path: Path, layout_fault: bool) -> None:
    root = Path(__file__).resolve().parents[2]
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--system",
            "--python",
            sys.executable,
            "--constraint",
            str(root / ".github/test-constraints.txt"),
            "playwright",
        ],
        check=True,
        timeout=120,
    )
    (tmp_path / "base").symlink_to(root, target_is_directory=True)
    if layout_fault:
        head = tmp_path / "head"
        shutil.copytree(root / "scripts", head / "scripts", ignore=shutil.ignore_patterns("__pycache__", ".coverage*"))
        css = head / "scripts/swarm_ledger/static/css/ledger.css"
        css.write_text(css.read_text() + "\n#main-content { transform: translateY(1px); }\n")
    else:
        (tmp_path / "head").symlink_to(root, target_is_directory=True)
    fault = tmp_path / "fault-chat"
    shutil.copytree(root / "scripts", fault / "scripts", ignore=shutil.ignore_patterns("__pycache__", ".coverage*"))
    chat = fault / "scripts/swarm_ledger/static/js/chat.js"
    source = chat.read_text()
    needle = 'return to && !text.startsWith("@") ? `@${to} ${text}` : text;'
    assert source.count(needle) == 1
    chat.write_text(source.replace(needle, "return text;"))
    logs = tmp_path / "logs"
    logs.mkdir()
    started = time.monotonic()
    result = subprocess.run(
        ["bash", str(root / "tests/swarm_ledger/equivalence.sh"), "page"],
        cwd=tmp_path,
        env={**os.environ, "RUNNER_TEMP": str(logs)},
        capture_output=True,
        text=True,
        timeout=180,
    )
    print(f"page replay seconds: {time.monotonic() - started:.3f}")
    print(result.stdout)
    print(result.stderr)
    for log in sorted(logs.glob("*.log")):
        print(f"{log.name}: {log.read_text()}")
    case = "ledger-equivalence-layout" if layout_fault else "ledger-equivalence"
    report = Path(os.environ.get("PROOF_REPORT_DIR", str(tmp_path / "reports"))) / case
    report.mkdir(parents=True, exist_ok=True)
    snapshots = {}
    for snapshot in sorted(tmp_path.glob("*-page.json")):
        shutil.copy2(snapshot, report / snapshot.name)
        snapshots[snapshot.stem] = json.loads(snapshot.read_text())
    if "base-page" in snapshots and "head-page" in snapshots:
        difference = first_difference(snapshots["base-page"], snapshots["head-page"])
        message = difference or "identical base and head snapshots"
        (report / "first-difference.txt").write_text(message + "\n")
        print(message)
    if layout_fault:
        assert result.returncode == 1, result.stdout + result.stderr
        assert "base-page.json head-page.json differ" in result.stdout
        before = snapshots["base-page"][0]["page"]
        shifted = snapshots["head-page"][0]["page"]
        assert before["html"] == shifted["html"]
        base_box = next(box for box in before["boxes"] if box[0] == "main-content")
        head_box = next(box for box in shifted["boxes"] if box[0] == "main-content")
        assert head_box == [*base_box[:2], base_box[2] + 1, *base_box[3:]]
        print("planted one pixel document shift rejected")
        return
    assert result.returncode == 0, result.stdout + result.stderr
    assert "planted chat fault rejected" in result.stdout
    clean = json.loads((tmp_path / "head-page.json").read_text())
    planted = json.loads((tmp_path / "fault-page.json").read_text())
    clean_chat = next(record for record in clean if record["step"] == "chat send")
    planted_chat = next(record for record in planted if record["step"] == "chat send")
    assert clean_chat["requests"] != planted_chat["requests"]
