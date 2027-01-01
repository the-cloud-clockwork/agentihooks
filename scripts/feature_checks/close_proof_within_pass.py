"""Live check that the close proof of one landing on a slow GitHub ends inside the merge pass, goes on from its kept
answers in the next ones until it closes, and takes no turn from another landing, asked of the installed merge pass with
GitHub, the store and the ledger answered from memory."""

import base64
import json
import subprocess
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch

from scripts.feature_checks import tests_only_close
from scripts.feature_checks.close_search_bounded import timed
from scripts.feature_checks.landing_question_bounded import Store
from scripts.feature_checks.tests_only_close import RAN, TEST
from scripts.tick.deadline import Deadline, nearest

BUDGET, READ_S, PAGES, PASSES = 60.0, 1.0, 120, 12
SLOW, QUICK = "slow", "quick"
LANDED = {SLOW: "a" * 40, QUICK: "d" * 40}
FIRST = "b" * 40
FILES = {LANDED[SLOW]: "docs/page.md", FIRST: TEST, LANDED[QUICK]: TEST}
SOURCE = base64.b64encode(b"def test_probe():\n    pass\n").decode()


def _commit(sha: str, message: str) -> dict[str, Any]:
    return {"sha": sha, "commit": {"message": message}}


def _history(path: str) -> list[dict[str, Any]]:
    """A page of the commits up to a landed one: the slow one has PAGES full pages and its first commit in the last."""
    page = int(path.rpartition("page=")[2])
    if LANDED[QUICK] in path:
        return [_commit(LANDED[QUICK], f"Repair, task {QUICK}")]
    if page > PAGES:
        return []
    first = _commit(FIRST, f"A first part, task {SLOW}") if page == PAGES else _commit("e" * 40, "Other work")
    return [*[_commit("e" * 40, "Other work")] * 99, first]


@dataclass
class Play:
    """Merge passes over a clock only GitHub moves, by READ_S for each read, cut at the time the read was given."""

    log: str = RAN
    clock: list[float] = field(default_factory=lambda: [0.0])
    asked: list[str] = field(default_factory=list[str])
    closed: list[str] = field(default_factory=list[str])
    rows: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])
    memory: Store = field(default_factory=Store)
    kept: Store = field(default_factory=Store)

    def land(self, name: str) -> None:
        from scripts.swarm import fresh_proof

        link = f"https://github.com/{fresh_proof.PACKAGE}/commit/{LANDED[name]}"
        self.rows[name] = {"id": name, "state": "open", "awaiting": fresh_proof.FRESH, "pr_url": link}

    def spend(self, path: str, limit: Deadline) -> bytes:
        given = limit.live()
        self.clock[0] += min(READ_S, given)
        if given < READ_S:
            raise subprocess.TimeoutExpired(path, given)
        self.asked.append(path)
        return self.answer(path)

    def rest(self, path: str, run: object) -> Any:
        from scripts.swarm.store import SwarmError

        try:
            return json.loads(self.spend(path, nearest(timed(self.clock).after(20))))
        except (OSError, subprocess.SubprocessError) as exc:
            raise SwarmError(f"GitHub API: {exc}") from exc

    def answer(self, path: str) -> bytes:
        from scripts.swarm import fresh_proof

        asked = path.removeprefix(f"repos/{fresh_proof.PACKAGE}/")
        if asked.endswith("/zip"):
            return tests_only_close.report()
        if asked.startswith("commits?"):
            found: Any = _history(asked)
        elif asked.startswith("commits/"):
            found = {"files": [{"filename": FILES[asked.removeprefix("commits/")[:40]]}]}
        elif asked.startswith("compare/"):
            found = {"status": "ahead"}
        elif asked.startswith("contents/"):
            found = {"content": SOURCE}
        else:
            found = tests_only_close.github(asked, TEST, "")
        return json.dumps(found).encode()

    def update_task(
        self, slug: str, task_id: str, fields: dict[str, Any], if_state: Any, if_match: Any
    ) -> dict[str, Any]:
        self.rows[task_id].update(fields)
        self.closed.append(task_id)
        return self.rows[task_id]

    def job_log(self, endpoint: str, fetch: Any) -> str:
        return self.log

    @contextmanager
    def played(self) -> Generator[None]:
        """The installed code over this GitHub, store and clock."""
        from scripts.swarm import fresh_proof, github_reads, linked_issues, merge_queue, name_wait, tests_only_proof
        from scripts.swarm import store as stores

        def download(reader: object, path: str, *, deadline: Deadline) -> bytes:
            return self.spend(path, deadline)

        doubles: list[tuple[Any, str, Any]] = [
            (stores, "shared_client", lambda: self.kept),
            (merge_queue, "rest", self.rest),
            (merge_queue.GitHubSourceControl, "download", download),
            (github_reads, "job_log", self.job_log),
            (tests_only_proof, "Deadline", timed(self.clock)),
            (fresh_proof, "_unloaded", _no),
            (linked_issues, "settle", _nothing),
            (name_wait, "ask", _nothing),
        ]
        with ExitStack() as stack:
            for target, name, value in doubles:
                stack.enter_context(patch.object(target, name, value))
            yield

    def run(self) -> float:
        """Run one merge pass and return the seconds it took."""
        from scripts.swarm import naming, ready

        began = self.clock[0]
        run = ready.Pass(self.memory, naming.build("engineer", "abc123", 1), self, _unread, _unread, 0)
        with self.played():
            ready.merge_pass(run, dict(self.rows), Deadline(began + BUDGET, lambda: self.clock[0]))
        return self.clock[0] - began

    def walked(self) -> list[str]:
        """The pages of the slow landing's history GitHub answered."""
        return [path for path in self.asked if f"/commits?sha={LANDED[SLOW]}" in path]


def _unread(url: str) -> None:
    return None


def _no(*_: object) -> bool:
    return False


def _nothing(*_: object) -> list[str]:
    return []


def holds() -> bool:
    """Whether every pass ends inside its budget, a landing that arrives behind a slow one closes in its first pass, the
    slow one closes after some passes with no page read twice, and one no run proves stays open."""
    play, unproven = Play(), Play(log="")
    play.land(SLOW)
    unproven.land(SLOW)
    walls = [play.run()]
    play.land(QUICK)
    walls.append(play.run())
    turn = play.closed == [QUICK]
    walls += [play.run() for _ in range(PASSES)]
    walls += [unproven.run() for _ in range(PASSES)]
    walked = play.walked()
    once = len(walked) == len(set(walked)) == PAGES + 1
    return max(walls) < BUDGET and turn and play.closed == [QUICK, SLOW] and once and not unproven.closed
