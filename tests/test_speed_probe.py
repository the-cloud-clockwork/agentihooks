import cProfile
import io
import pstats
import time
from pathlib import Path

import pytest

import tests.ci_lab.test_executors as lab
import tests.swarm_ledger.test_stamp_retention as stamps
import tests.test_swarm_packaging as packaging
from scripts.ci_mutation import plan, scope
from tests.ci_lab.test_executors import counted_trampolines, venv  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("size", [40, 20, 10, 6])
def test_lab(size, tmp_path, monkeypatch, venv, counted_trampolines):  # noqa: F811
    monkeypatch.setattr(lab, "BIG_FUNCTIONS", size)
    tree = lab.big_tree(tmp_path)
    grader = lab.folder(tmp_path, "grader", {})
    settings = lab.mutation_settings(tmp_path)
    said = []

    def measured(name, count, traced=True):
        pod = lab.copies_pod(tmp_path / name, lab.OwnedCopies(tree, grader, name))
        leases = [lab.big_lease(index) for index in range(count)]
        counted_trampolines.clear()
        since = time.monotonic()
        work = lambda: lab.graded_together(pod, settings, leases, tmp_path / f"{name}-runs")  # noqa: E731
        peak = lab.peak_bytes(work) if traced else work() and 0
        said.append(
            f"{name}: {time.monotonic() - since:.2f}s peak {peak / 1e6:.2f}MB builds {len(counted_trampolines)}"
        )

    measured("cold", 1)
    measured("untraced", 1, False)
    measured("one", 1)
    measured("four", 4)
    monkeypatch.setattr(
        lab.executors.Trampolines, "put", lambda self, tree, base, head: lab.executors._trampolined(tree, base, head)
    )
    measured("planted", 4)
    pytest.fail(f"PROBE lab {size} | " + " | ".join(said))


@pytest.mark.parametrize("expired, writes", [(6000, 9), (2600, 5), (1700, 4)])
@pytest.mark.parametrize("cap", [800, 100000])
def test_prune(expired, writes, cap, tmp_path, monkeypatch):
    monkeypatch.setattr(stamps.stamp_retention, "CAP", cap)
    since = time.monotonic()
    repo, _, count = stamps.seeded(tmp_path, monkeypatch, expired, 1000)
    seeded = time.monotonic() - since
    for n in range(writes):
        repo.apply_ops("ledger", ops=[{**stamps.CHAT, "id": f"m{n}"}])
    with repo.connect() as connection:
        rows = [
            paths
            for (paths,) in connection.execute(
                "SELECT paths FROM row_changes WHERE slug=? ORDER BY generation DESC LIMIT ?", ("ledger", writes)
            )
        ]
    counts = ["null" if row == "null" else stamps.pruned(row) for row in reversed(rows)]
    pytest.fail(
        f"PROBE prune {expired} cap {cap} | seed {seeded:.2f}s all {time.monotonic() - since:.2f}s {count} {counts}"
    )


def test_image():
    started = [
        f"scripts.{package}.{source.stem}"
        for package in ("hub", "swarm_ledger")
        for source in (ROOT / "scripts" / package).glob("*.py")
    ]
    entries = ["scripts.swarm.controller", *started]
    since = time.monotonic()
    before = packaging._image_files(ROOT, entries)
    old = time.monotonic() - since
    real, skipped, spent = packaging._unpackaged_files, [], [0.0]

    def gated(root, tree, source):
        begun = time.monotonic()
        try:
            if "__file__" not in source.read_text():
                skipped.append(source)
                return set()
            return real(root, tree, source)
        finally:
            spent[0] += time.monotonic() - begun

    packaging._unpackaged_files = gated
    try:
        since = time.monotonic()
        after = packaging._image_files(ROOT, entries)
        new = time.monotonic() - since
    finally:
        packaging._unpackaged_files = real
    pytest.fail(
        f"PROBE image | {old:.2f}s then {new:.2f}s, same {before == after}, skipped {len(skipped)}, rest {spent[0]:.2f}s"
    )


def test_planner():
    since = time.monotonic()
    everything = plan.every_test(ROOT)
    chosen = plan.select_tests(ROOT, Path("scripts/ci_mutation/plan.py"))
    select = time.monotonic() - since
    since = time.monotonic()
    plan.validate_tests(ROOT, everything)
    cold = time.monotonic() - since
    since = time.monotonic()
    plan.validate_tests(ROOT, everything)
    warm = time.monotonic() - since
    since = time.monotonic()
    with scope.held_tests(ROOT):
        plan.select_tests(ROOT, Path("scripts/ci_mutation/plan.py"))
    held = time.monotonic() - since
    profile = cProfile.Profile()
    profile.enable()
    plan.validate_tests(ROOT, everything)
    profile.disable()
    text = io.StringIO()
    pstats.Stats(profile, stream=text).sort_stats("tottime").print_stats(12)
    pytest.fail(
        f"PROBE planner {len(everything)} chosen {len(chosen)} | select {select:.2f}s, validate {cold:.2f}s, again"
        f" {warm:.2f}s, held select {held:.2f}s\n{text.getvalue()}"
    )


@pytest.mark.parametrize("kept, more", [(150, ()), (20, ()), (20, ("phases", "notifications"))])
def test_corpus(kept, more, tmp_path, monkeypatch):
    import copy

    import tests.swarm_ledger.test_partial_rebuild_corpus as corpus

    monkeypatch.setattr(corpus, "KEPT", kept)
    monkeypatch.setattr(corpus, "TRIMMED", (*corpus.TRIMMED, *more))
    since = time.monotonic()
    cut = corpus.trimmed()
    read = time.monotonic() - since
    said = [f"read {read:.2f}s"]
    ran = {}
    for full in (False, True):
        since = time.monotonic()
        ran[full] = corpus.run(tmp_path / str(full), lambda: copy.deepcopy(cut), full=full)
        said.append(f"full={full} {time.monotonic() - since:.2f}s")
    warm, whole = ran[False], ran[True]
    said.append(f"same {[warm[k] == whole[k] for k in ('outputs', 'writes', 'rows')]}")
    said.append(f"applied {sum(1 for o in warm['outputs'] if o['reply'].get('applied'))} of {len(cut['ops'])}")
    keys = ("storage_write_serializations", "storage_write_serialized_bytes")
    said.append(f"warm {[warm[k] for k in keys]} full {[whole[k] for k in keys]}")
    pytest.fail(f"PROBE corpus {kept} {more} | " + " | ".join(said))
