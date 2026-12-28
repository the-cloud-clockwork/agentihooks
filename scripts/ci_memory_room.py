import argparse
import ast
from pathlib import Path

OWNERS = {
    ("tests.memory_room", "free_bytes"),
    ("tests.swarm_ledger.chrome", "in_memory"),
    ("tests.gates.test_claim_stop_executor", "test_the_ledger_of_the_rig_waits_on_no_disk"),
}


def free_reads(tree: ast.AST) -> list[tuple[str, int]]:
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}

    def owner(node: ast.AST) -> str:
        names: list[str] = []
        while node in parents:
            node = parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.append(node.name)
        return ".".join(reversed(names))

    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases.update((alias.asname or alias.name, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module == "shutil":
            aliases.update((alias.asname or alias.name, f"shutil.{alias.name}") for alias in node.names)

    directories = {
        (owner(node), ast.unparse(node.func.value))
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "is_dir"
    }

    def disk_call(node: ast.AST) -> bool:
        if not isinstance(node, ast.Call) or not node.args:
            return False
        name, *rest = ast.unparse(node.func).split(".")
        return (
            ".".join([aliases.get(name, name), *rest]) == "shutil.disk_usage"
            and (owner(node), ast.unparse(node.args[0])) in directories
        )

    assigned: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            if any(disk_call(child) for child in ast.walk(node.value)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                assigned.update((owner(node), target.id) for target in targets if isinstance(target, ast.Name))
    return [
        (owner(node), node.lineno)
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and node.attr == "free"
        and (disk_call(node.value) or (isinstance(node.value, ast.Name) and (owner(node), node.value.id) in assigned))
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    root = parser.parse_args(argv).root.resolve()
    files = sorted((root / "tests").rglob("*.py"))
    problems: list[str] = []
    if not files:
        problems.append("no Python test files found")
    for file in files:
        relative = file.relative_to(root).as_posix()
        try:
            source = file.read_text()
            if "disk_usage" not in source:
                continue
            tree = ast.parse(source, filename=relative)
        except (OSError, UnicodeError, SyntaxError) as error:
            problems.append(f"{relative}: {error}")
            continue
        module = relative.removesuffix(".py").replace("/", ".")
        for name, line in free_reads(tree):
            if (module, name) not in OWNERS:
                problems.append(
                    f"{relative}:{line}: use tests.memory_room.free_bytes instead of copying the room check"
                )
    for problem in problems:
        print(f"::error::{problem}")
    print(f"Test memory room: {len(files)} files, {len(problems)} problems")
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
