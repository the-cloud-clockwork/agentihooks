import hashlib
import json
import re
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, TextIO

SHARED_CHUNK = 1 << 27
TOKEN = re.compile(r"[^ \t\n\r]")


@dataclass(frozen=True)
class SharedStats:
    folder: Path
    head: str
    part: tuple[int, int] | None = None

    def group(self, index: int) -> "SharedStats":
        return replace(self, folder=self.folder / f"group-{index}")


def stats_key(head: str, selected: dict[str, tuple[set[int], list[str]]]) -> str:
    files = {path: [sorted(lines), sorted(tests)] for path, (lines, tests) in selected.items()}
    return hashlib.sha256(json.dumps({"head": head, "files": files}, sort_keys=True).encode()).hexdigest()


def write_part(
    path: Path,
    key: str,
    part: tuple[int, int],
    results: list[dict[str, Any]],
    split: str = "",
    divided: Sequence[list[str]] = (),
) -> None:
    """Write one part without its results' dependency lists, 99 percent of its size, which only the stats cache reads.
    One of several parts also tells how all of them divided the tests, so the others tell what a lost one held."""
    index, total = part
    kept = [{name: value for name, value in result.items() if name != "dependencies"} for result in results]
    document: dict[str, Any] = {"key": key, "part": index, "parts": total, "results": kept, "split": split}
    if total > 1 and divided:
        document["divided"] = divided
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document))


def lost_parts(folder: Path) -> dict[int, list[str]]:
    """Return the tests of each part that is not in the folder, as a part that is there tells them."""
    files = sorted(folder.glob("part-*.json")) if folder.is_dir() else []
    divided: list[list[str]] = json.loads(files[0].read_text()).get("divided", []) if files else []
    arrived = {file.name for file in files}
    return {part: tests for part, tests in enumerate(divided) if f"part-{part}.json" not in arrived}


def split_key(parts: list[list[str]]) -> str:
    return hashlib.sha256(json.dumps([sorted(part) for part in parts]).encode()).hexdigest()


def parts_refusal(parts: list[dict[str, Any]], key: str, lost: Collection[int] = ()) -> str:
    if stale := sorted(part["part"] for part in parts if part["key"] != key):
        return f"mutation stats stale: parts {stale} were collected for another commit or selection"
    totals = {part["parts"] for part in parts}
    found = sorted(part["part"] for part in parts)
    if len(totals) != 1 or sorted([*found, *(set(lost) - set(found))]) != list(range(max(totals))):
        return f"mutation stats missing: found parts {found} of {sorted(totals)}"
    if len({part.get("split", "") for part in parts}) > 1:
        return "mutation stats split differs: the parts divided the tests on different timings"
    return ""


def load_parts(folder: Path, key: str, lost: Collection[int] = ()) -> tuple[list[dict[str, Any]], str]:
    files = sorted(folder.glob("part-*.json")) if folder.is_dir() else []
    if not files:
        return [], f"mutation stats missing: no stats part in {folder}"
    parts = [json.loads(file.read_text()) for file in files]
    if reason := parts_refusal(parts, key, lost):
        return [], reason
    return [result for part in parts for result in part["results"]], ""


def copy_results(file: Path, stream: TextIO, separator: str) -> tuple[dict[str, Any], str]:
    part = json.loads(file.read_text())
    for result in part.pop("results"):
        stream.write(separator)
        stream.write(json.dumps(result))
        separator = ", "
    return part, separator


def write_shared(folder: Path, key: str, target: Path, lost: Collection[int] = ()) -> str:
    files = sorted(folder.glob("part-*.json")) if folder.is_dir() else []
    if not files:
        return f"mutation stats missing: no stats part in {folder}"
    partial = target.with_name(f"{target.name}.partial")
    heads: list[dict[str, Any]] = []
    separator = ""
    with partial.open("w") as stream:
        stream.write("[")
        for file in files:
            head, separator = copy_results(file, stream, separator)
            heads.append(head)
        stream.write("]")
    if reason := parts_refusal(heads, key, lost):
        partial.unlink()
        return reason
    partial.replace(target)
    return ""


def next_text(stream: TextIO, text: str, index: int) -> tuple[str, int]:
    while not (found := TOKEN.search(text, index)):
        if not (text := stream.read(SHARED_CHUNK)):
            raise json.JSONDecodeError("Expecting value", text, 0)
        index = 0
    return text, found.start()


def read_shared(path: Path) -> Iterator[dict[str, Any]]:
    decoder = json.JSONDecoder()
    with path.open() as stream:
        text, index = next_text(stream, "", 0)
        if text[index] != "[":
            raise json.JSONDecodeError("Expecting '['", text, index)
        text, index = next_text(stream, text, index + 1)
        while text[index] != "]":
            try:
                result, index = decoder.raw_decode(text, index)
            except json.JSONDecodeError:
                if not (block := stream.read(SHARED_CHUNK)):
                    raise
                text, index = text[index:] + block, 0
                continue
            yield result
            text, index = next_text(stream, text, index)
            if text[index] == ",":
                text, index = next_text(stream, text, index + 1)
            elif text[index] != "]":
                raise json.JSONDecodeError("Expecting ',' delimiter", text, index)
