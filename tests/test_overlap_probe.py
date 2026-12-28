import contextlib
import threading
import time
import tracemalloc

import pytest

import tests.ci_lab.test_executors as lab
from tests.ci_lab.test_executors import counted_trampolines, venv  # noqa: F401


@pytest.mark.parametrize("size", [40, 12, 6])
def test_lab(size, tmp_path, monkeypatch, venv, counted_trampolines):  # noqa: F811
    monkeypatch.setattr(lab, "BIG_FUNCTIONS", size)
    tree = lab.big_tree(tmp_path)
    grader = lab.folder(tmp_path, "grader", {})
    settings = lab.mutation_settings(tmp_path)
    said = []
    marks = []
    begun = [0.0]
    meeting = []

    def mark(name):
        now = tracemalloc.get_traced_memory()
        marks.append(
            f"{threading.current_thread().name[-9:]} {name} {time.monotonic() - begun[0]:.2f}s"
            f" {now[0] / 1e6:.1f}/{now[1] / 1e6:.1f}"
        )

    import mutmut.mutation.file_mutation as library

    from scripts.ci_lab import expand_mutation

    combine, functions = library.combine_mutations_to_source, expand_mutation.changed_functions

    def combined(*args):
        mark("combine")
        for barrier in meeting:
            with contextlib.suppress(threading.BrokenBarrierError):
                barrier.wait(5)
        try:
            return combine(*args)
        finally:
            mark("combined")

    def parsed(*args):
        mark("parse")
        return functions(*args)

    monkeypatch.setattr(library, "combine_mutations_to_source", combined)
    monkeypatch.setattr(expand_mutation, "changed_functions", parsed)

    def measured(name, count):
        pod = lab.copies_pod(tmp_path / name, lab.OwnedCopies(tree, grader, name))
        leases = [lab.big_lease(index) for index in range(count)]
        counted_trampolines.clear()
        marks.clear()
        begun[0] = time.monotonic()
        peak = lab.peak_bytes(lambda: lab.graded_together(pod, settings, leases, tmp_path / f"{name}-runs"))
        said.append(f"{name}: {time.monotonic() - begun[0]:.2f}s peak {peak / 1e6:.2f}MB\n  " + "\n  ".join(marks))

    measured("warm", 1)
    measured("one", 1)
    measured("four", 4)
    monkeypatch.setattr(
        lab.executors.Trampolines, "put", lambda self, tree, base, head: lab.executors._trampolined(tree, base, head)
    )
    measured("planted", 4)
    meeting.append(threading.Barrier(4))
    measured("planted-met", 4)
    pytest.fail(f"PROBE lab {size}\n" + "\n".join(said))
