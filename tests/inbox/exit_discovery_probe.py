import hashlib
import json
import os
import subprocess
from pathlib import Path


def test_export_exit_mutation_diffs() -> None:
    import libcst as cst
    from mutmut.__main__ import (
        orig_function_and_class_names_from_key,
        read_mutant_function,
        read_original_function,
    )

    from scripts.ci_mutation.report import evaluate, function_start, mutant_identity, mutation_diff, mutation_lines
    from scripts.ci_mutation.scope import changed_lines
    from scripts.ci_mutation.selection import selected_mutants

    head = "e88d7e43604e1181f1ef6fe3fc624db512128328"
    base = subprocess.check_output(["git", "merge-base", head, "origin/dev"], text=True).strip()
    root = Path(os.environ["PROOF_REPORT_DIR"]) / "exit-mutant-source"
    root.mkdir(parents=True, exist_ok=True)
    files = []
    for path in [
        "scripts/inbox/exits.py",
        "scripts/inbox/open_mailboxes.py",
        "scripts/inbox/seats.py",
        "scripts/inbox/store.py",
    ]:
        source = subprocess.check_output(["git", "show", f"{head}:{path}"], text=True)
        diff = subprocess.check_output(["git", "diff", "--unified=0", base, head, "--", path], text=True)
        changed = changed_lines(diff)
        code, names = selected_mutants(path, source, changed)
        module = cst.parse_module(code)
        rows = []
        for name in names:
            _, class_name = orig_function_and_class_names_from_key(name)
            original = cst.Module([read_original_function(module, name)]).code.strip()
            mutated = cst.Module([read_mutant_function(module, name)]).code.strip()
            start = function_start(source, original, class_name)
            rows.append(
                {
                    "name": name,
                    "status": "source-only",
                    "lines": sorted(mutation_lines(original, mutated, start)),
                    "fingerprint": hashlib.sha256((original + "\0" + mutated).encode()).hexdigest(),
                    "identity": mutant_identity(original, mutated),
                    "diff": mutation_diff(path, original, mutated, start),
                }
            )
        files.append(evaluate(path, rows, changed, {}))
    (root / "source.json").write_text(json.dumps({"head": head, "files": files}, indent=2) + "\n")
    assert files and all(file["failures"] for file in files)
