import contextlib
import io
import json
import os
import sys
import unittest
import unittest.mock
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "swarm_ledger"
sys.path.insert(0, str(SCRIPTS))
from scripts.swarm_ledger import ledger_core as core  # noqa: E402
from scripts.swarm_ledger import ledger_server as server  # noqa: E402
from scripts.swarm_ledger import new_ledger  # noqa: E402
from scripts.swarm_ledger.storage import default as default_repository
from tests.swarm_ledger import legacy_page  # noqa: E402
from tests.swarm_ledger.ledger_page import browser_home

repository = default_repository()

T0 = 1_800_000_000_000
CONTENT = {
    "title": "Small work",
    "overview": "o",
    "sources": [],
    "phases": [{"title": "look", "description": "d"}, {"title": "fix", "description": "d"}],
    "questions": [],
    "followups": [],
}


def at(ms):
    return unittest.mock.patch.object(core, "now_ms", return_value=ms)


def create(slug, *argv, env=None):
    path = core.LEDGER_DIR / f".content-{slug}.json"
    path.write_text(json.dumps(CONTENT), encoding="utf-8")
    out = io.StringIO()
    argv = ["agentihooks ledger new", "--content", str(path), *argv]
    with (
        unittest.mock.patch.object(new_ledger, "built_slug", lambda args: slug),
        unittest.mock.patch.object(sys, "argv", argv),
        unittest.mock.patch.dict(os.environ, env or {}),
        contextlib.redirect_stdout(out),
    ):
        new_ledger.main()
    return json.loads(out.getvalue().splitlines()[0])


def state(slug):
    return repository.get_document(slug)


class SizeOnCreate(unittest.TestCase):
    def test_a_ledger_is_small_by_default_and_its_creator_joins_as_worker(self):
        with at(T0):
            out = create("size-small", "--as", "worker-1")
        self.assertEqual((out["size"], out["joined"]), ("small", "worker-1"))
        found = state("size-small")
        self.assertEqual(found["size"], "small")
        self.assertEqual(found["_meta"]["members"]["worker-1"]["role"], "member")

    def test_the_creator_name_falls_back_to_the_agent_name(self):
        with at(T0):
            out = create("size-env", env={"AGENTIHOOKS_AGENT_NAME": "env-worker"})
        self.assertEqual(out["joined"], "env-worker")
        self.assertIn("env-worker", state("size-env")["_meta"]["members"])

    def test_a_small_ledger_without_a_worker_name_is_refused_and_not_written(self):
        with unittest.mock.patch.dict(os.environ), self.assertRaises(SystemExit) as refused:
            os.environ.pop("AGENTIHOOKS_AGENT_NAME", None)
            create("size-nameless")
        self.assertIn("--as", str(refused.exception.code))
        self.assertFalse(repository.exists("size-nameless"))

    def test_a_swarm_ledger_needs_no_worker(self):
        with at(T0):
            out = create("proof-a1b2c3-size-1", "--size", "swarm")
        self.assertEqual(out["size"], "swarm")
        self.assertNotIn("joined", out)
        self.assertEqual(state("proof-a1b2c3-size-1")["size"], "swarm")
        self.assertEqual(state("proof-a1b2c3-size-1")["_meta"]["members"], {})

    def test_size_set_turns_a_small_ledger_into_a_swarm_ledger(self):
        with at(T0):
            create("size-grow", "--as", "w")
        core.sync("size-grow", ops=[{"op": "size_set", "id": "s1", "by": "swarm", "size": "swarm"}])
        self.assertEqual(state("size-grow")["size"], "swarm")
        with self.assertRaises(ValueError):
            core.check_body({"ops": [{"op": "size_set", "id": "s2", "by": "swarm", "size": "huge"}]})

    @pytest.mark.browser
    def test_home_shows_each_ledger_size_and_an_unsized_ledger_counts_as_swarm(self):
        with at(T0):
            create("home-small", "--as", "w")
            create("proof-a1b2c3-home-1", "--size", "swarm")
        html_path = legacy_page.paths("home-legacy", core)[0]
        html_path.write_text(legacy_page.render(new_ledger.build_doc(CONTENT, size=None), "home-legacy", 8765))
        core.sync("home-legacy")
        sizes = {s["slug"]: s["size"] for s in server.ledger_summaries()}
        self.assertEqual(
            (sizes["home-small"], sizes["proof-a1b2c3-home-1"], sizes["home-legacy"]), ("small", "swarm", "swarm")
        )
        home = browser_home(server)
        self.assertIn('<span class="kind" role="cell">small</span>', home)
        self.assertIn('<span class="kind" role="cell">swarm</span>', home)


if __name__ == "__main__":
    unittest.main()
