def compact() -> bool:
    import hashlib
    import json
    import tracemalloc
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from scripts.ci_lab import digests, manifest_cache, units
    from scripts.ci_lab.objects import LocalObjects, unit_path

    member = "tests/test_batch.py::test_case"
    payload = json.dumps({"tests": {member: {"files": ["source.py"], "outside": ["outside/path.py"] * 32768}}}).encode()
    digest = hashlib.sha256(payload).hexdigest()
    toolchain = digests.Toolchain("3.12", {}, "", "", "fresh-session", {})
    key = digests.test_key(digests.TestInputs({member: digest}, {}, ("pytest",), toolchain))
    with TemporaryDirectory(prefix="lab-batch-check-") as folder:
        root = Path(folder)
        objects = LocalObjects(root)
        objects.write_once("replay/manifest.json", payload)
        tracing = tracemalloc.is_tracing()
        if not tracing:
            tracemalloc.start()
        try:
            before = tracemalloc.get_traced_memory()[0]
            found = [
                units.Unit("test", key, (member,), objects.read("replay/manifest.json").decode(), digest)
                for _ in range(12)
            ]
            retained = tracemalloc.get_traced_memory()[0] - before
        finally:
            if not tracing:
                tracemalloc.stop()
        if retained >= 1024**2 or any(unit.manifest.encode() != payload for unit in found):
            return False
        stored = unit_path("test", key, "manifest")
        return (
            manifest_cache.keep_manifests(objects, [found[0], found[0]]) == 1
            and manifest_cache.keep_manifests(objects, [found[0]]) == 0
            and objects.keys(stored.rsplit("/", 1)[0]) == [stored]
            and LocalObjects(root).read(stored) == payload
            and all(unit.manifest_digest == digest and unit.members == (member,) for unit in found)
        )


check = compact
