"""Live check that a file added to the type gate's sources leaves the files read before every other source as they were."""


def kept() -> bool:
    """Whether the loaded gate cuts a thousand sources into runs that one more source changes for no other source."""
    from scripts import type_gate

    def before(files: list[str]) -> dict[str, list[str]]:
        return {path: run[:index] for run in type_gate.runs(files) for index, path in enumerate(run)}

    files = [f"tests/test_{index:04}.py" for index in range(1000)]
    added = "tests/test_0000_added.py"
    after = before(sorted([*files, added]))
    return {path: [near for near in after[path] if near != added] for path in files} == before(files)
