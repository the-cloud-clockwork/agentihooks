"""One run grades every named plant together on one clean twin of its base."""

import json
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import plant_grade, plant_proofs, plant_publish
from scripts.ci_lab.digests import GradeInputs, grade_key
from tests.ci_lab.test_plant_publish import GitHub, git

pytestmark = pytest.mark.unit
REPOSITORY = "https://github.com/acme/widgets"
ADDED = {"path": "tests/ci_lab/test_own.py", "before": "", "after": "healthy\n"}
PLANTS: dict[str, dict[str, Any]] = {
    "one": {"gate": "one", "reason": "broke", "edits": [{"path": "sample.py", "before": "before", "after": "1"}]},
    "two": {"gate": "two", "reason": "broke", "edits": [{"path": "sample.py", "before": "before", "after": "2"}]},
    "own": {
        "gate": "own",
        "reason": "broke",
        "twin": [ADDED],
        "edits": [{"path": ADDED["path"], "before": "healthy", "after": "broken"}],
    },
}
SHARED = "clean twin"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    catalog = root / plant_proofs.CATALOG
    catalog.mkdir(parents=True)
    (root / "sample.py").write_text("before\n")
    for name, plant in PLANTS.items():
        (catalog / f"{name}.json").write_text(json.dumps(plant))
    git(root, "init", "-q")
    git(root, "config", "user.name", "Many")
    git(root, "config", "user.email", "many@example.invalid")
    git(root, "add", ".")
    git(root, "commit", "-qm", "Seed")
    return root


class Lab:
    """Grades each pushed head by the subject of its commit: a plant turns its own gate red."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.now = 0.0
        self.pushed: list[str] = []
        self.pushed_at: list[float] = []
        self.sleeps: list[float] = []
        self.reads: list[str] = []
        self.lasts: dict[str, float] = {}
        self.wrong: set[str] = set()
        self.refused: dict[str, int] = {}
        self.unpushable: set[str] = set()

    def subject(self, head: str) -> str:
        return git(self.root, "show", "-s", "--format=%s", head).removeprefix("CI lab ")

    def push(self, root: Path, pair: plant_proofs.Pair, head: str, repository: str) -> None:
        subject = self.subject(head)
        if subject in self.unpushable:
            raise subprocess.CalledProcessError(1, ["gh", "api"], stderr="gh: refused\n")
        self.pushed.append(subject)
        self.pushed_at.append(self.now)

    def fetch(self, path: str, timeout_s: float) -> Mapping[str, Any]:
        head = path.split("/")[4]
        subject = self.subject(head)
        self.reads.append(subject)
        assert subject in self.pushed
        if self.refused.get(subject, 0):
            self.refused[subject] -= 1
            raise subprocess.CalledProcessError(1, ["gh", "api"], stderr="gh: HTTP 502\n")
        base = git(self.root, "rev-parse", "HEAD")
        run = grade_key(GradeInputs(REPOSITORY, head, base, "pull_request", base))
        name, _, side = subject.rpartition(" ")
        red = (side == "plant") != (subject in self.wrong)
        gates = {gate: "success" for gate in (*PLANTS, "required")}
        if red:
            gates |= {name if side == "plant" else "one": "failure", "required": "failure"}
        done = self.now >= self.pushed_at[self.pushed.index(subject)] + self.lasts.get(subject, 0)
        return {
            "check_runs": [
                {
                    "name": f"lab/{gate}",
                    "conclusion": conclusion,
                    "external_id": run,
                    "status": "completed" if done else "in_progress",
                    "output": {"text": "broke", "summary": ""},
                    "html_url": f"{REPOSITORY}/runs/{subject.replace(' ', '-')}",
                }
                for gate, conclusion in gates.items()
            ]
        }

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def ports(self) -> plant_grade.Ports:
        return plant_grade.Ports(self.fetch, self.sleep, lambda: self.now, self.push)


def grade(root: Path, lab: Lab, *names: str, timeout_s: float = 600) -> dict[str, dict[str, str] | Exception]:
    return dict(plant_grade.prove_all(root, names, "HEAD", REPOSITORY, lab.ports(), timeout_s))


@pytest.mark.feature("lab-plants-one-clean-twin")
def test_plants_without_twin_edits_share_one_clean_twin_of_their_base(root: Path) -> None:
    one, two, own = (plant_proofs.prepare(root, name, "HEAD") for name in PLANTS)
    assert one.green == two.green != own.green
    assert (one.clean, two.clean, own.clean) == (True, True, False)
    assert git(root, "rev-parse", f"{one.red}^", f"{two.red}^").split() == [one.green, one.green]
    assert git(root, "rev-parse", f"{one.green}^") == one.base
    git(root, "commit", "--allow-empty", "-qm", "Advance the base")
    assert plant_proofs.prepare(root, "one", "HEAD").green != one.green


@pytest.mark.feature("lab-plants-one-clean-twin")
def test_the_shared_twin_has_a_branch_of_its_own_and_is_published_once(root: Path) -> None:
    api = GitHub(root)
    pairs = [plant_proofs.prepare(root, name, "HEAD") for name in PLANTS]
    for pair in pairs:
        plant_publish.publish(root, pair, pair.green, REPOSITORY, api)
    for pair in pairs:
        plant_publish.publish(root, pair, pair.red, REPOSITORY, api)
    base = pairs[0].base
    listed = git(root, "for-each-ref", "--format=%(refname:lstrip=3) %(objectname)", "refs/heads/diffcheck")
    assert dict(line.split() for line in listed.splitlines()) == {
        f"lab-plant-clean-twin-{base}": pairs[0].green,
        **{f"lab-plant-{pair.name}-{base}": pair.red for pair in pairs},
    }
    messages = [body["message"] for _, path, body in api.calls if path.endswith("/commits") and body]
    assert messages.count("CI lab clean twin\n") == 1


@pytest.mark.feature("lab-plants-one-clean-twin")
def test_a_twin_another_run_published_at_the_same_moment_is_taken(root: Path) -> None:
    api = GitHub(root)
    pair = plant_proofs.prepare(root, "one", "HEAD")

    def raced(tip: str) -> Any:
        def request(method: str, path: str, body: Mapping[str, Any] | None) -> Any:
            if path.endswith("/refs") and body:
                git(root, "update-ref", body["ref"], tip)
                raise subprocess.CalledProcessError(1, ["gh", "api"], stderr="gh: Reference already exists")
            return api(method, path, body)

        return request

    plant_publish.publish(root, pair, pair.green, REPOSITORY, raced(pair.green))
    git(root, "update-ref", "-d", f"refs/heads/diffcheck/lab-plant-clean-twin-{pair.base}")
    with pytest.raises(subprocess.CalledProcessError):
        plant_publish.publish(root, pair, pair.green, REPOSITORY, raced(pair.base))


@pytest.mark.feature("lab-plants-one-clean-twin")
def test_every_plant_of_a_run_is_graded_together_on_one_clean_grade(root: Path) -> None:
    lab = Lab(root)
    lab.lasts = {"clean twin": 60, "own twin": 60, "one plant": 100, "two plant": 100, "own plant": 100}
    results = grade(root, lab, "one", "two", "own")
    assert lab.pushed == ["clean twin", "own twin", "one plant", "two plant", "own plant"]
    assert lab.now < 200
    rows = [row for row in results.values() if isinstance(row, dict)]
    assert [row["plant"] for row in rows] == ["one", "two", "own"]
    assert [row["green"].rsplit("/", 1)[1] for row in rows] == ["clean-twin", "clean-twin", "own-twin"]
    assert rows[0]["green_run"] == rows[1]["green_run"] != rows[2]["green_run"]


@pytest.mark.feature("lab-plants-one-clean-twin")
def test_a_plant_that_is_not_caught_is_named_and_the_others_stand(root: Path) -> None:
    lab = Lab(root)
    lab.wrong = {"two plant"}
    results = grade(root, lab, "one", "two", "own")
    assert isinstance(results["one"], dict) and isinstance(results["own"], dict)
    assert "two plant grade has the wrong verdict" in str(results["two"])


@pytest.mark.feature("lab-plants-one-clean-twin")
def test_a_red_clean_twin_stops_the_run_with_its_reason(root: Path) -> None:
    lab = Lab(root)
    lab.wrong = {"clean twin"}
    results = grade(root, lab, "one", "two", "own")
    assert list(results) == [SHARED]
    assert "twin grade has the wrong verdict: ['one', 'required']" in str(results[SHARED])
    assert "one plant" not in lab.pushed and "own plant" not in lab.pushed


@pytest.mark.parametrize("fault", ["unpushable", "unfinished"])
@pytest.mark.feature("lab-plants-one-clean-twin")
def test_a_clean_twin_without_a_grade_stops_the_run(root: Path, fault: str) -> None:
    lab = Lab(root)
    if fault == "unpushable":
        lab.unpushable = {"clean twin"}
    else:
        lab.lasts = {"clean twin": 1000}
    assert list(grade(root, lab, "one", "two")) == [SHARED]
    assert not [subject for subject in lab.pushed if subject.endswith("plant")]


@pytest.mark.feature("lab-plants-one-clean-twin")
def test_a_red_twin_of_its_own_holds_back_its_plant_alone(root: Path) -> None:
    lab = Lab(root)
    lab.wrong = {"own twin"}
    results = grade(root, lab, "one", "own")
    assert isinstance(results["one"], dict)
    assert "own twin grade has the wrong verdict" in str(results["own"])
    assert "own plant" not in lab.pushed


@pytest.mark.feature("lab-plants-one-clean-twin")
def test_a_plant_the_base_or_github_refuses_leaves_the_others_graded(root: Path) -> None:
    fixture = root / plant_proofs.CATALOG / "one.json"
    fixture.write_text(json.dumps({**PLANTS["one"], "edits": [{"path": "sample.py", "before": "gone", "after": "1"}]}))
    lab = Lab(root)
    lab.unpushable = {"two plant"}
    results = grade(root, lab, "one", "two", "own")
    assert "exactly once" in str(results["one"])
    assert isinstance(results["two"], subprocess.CalledProcessError)
    assert isinstance(results["own"], dict)


@pytest.mark.feature("lab-plants-one-clean-twin")
def test_a_slow_plant_expires_alone_at_the_end_of_the_run(root: Path) -> None:
    lab = Lab(root)
    lab.lasts = {"one plant": 1000}
    results = grade(root, lab, "one", "two")
    assert isinstance(results["one"], TimeoutError)
    assert isinstance(results["two"], dict)
    assert lab.now == 600


@pytest.mark.feature("lab-plants-one-clean-twin")
def test_a_slow_twin_of_its_own_holds_no_other_plant_back(root: Path) -> None:
    lab = Lab(root)
    lab.lasts = {"own twin": 1000}
    results = grade(root, lab, "one", "own")
    assert isinstance(results["one"], dict)
    assert isinstance(results["own"], TimeoutError)
    assert "own plant" not in lab.pushed
    assert lab.pushed_at[lab.pushed.index("one plant")] < 10


@pytest.mark.feature("lab-plants-one-clean-twin")
def test_a_plant_whose_turn_comes_after_the_time_limit_is_named_and_not_pushed(root: Path) -> None:
    lab = Lab(root)
    lab.lasts = {"clean twin": 9}
    results = grade(root, lab, "one", "two", timeout_s=12)
    assert {type(result) for result in results.values()} == {TimeoutError}
    assert list(results) == ["one", "two"]
    assert lab.pushed == ["clean twin", "one plant"]


@pytest.mark.feature("lab-plants-one-clean-twin")
def test_a_failed_read_is_tried_again_and_a_lasting_one_is_the_reason(root: Path) -> None:
    lab = Lab(root)
    lab.refused = {"one plant": plant_grade.READ_TRIES - 1, "two plant": plant_grade.READ_TRIES}
    results = grade(root, lab, "one", "two")
    assert isinstance(results["one"], dict)
    assert isinstance(results["two"], subprocess.CalledProcessError)


@pytest.mark.feature("lab-plants-one-clean-twin")
def test_the_pause_between_reads_grows_with_the_grades_that_wait(root: Path) -> None:
    names = [f"many-{index}" for index in range(20)]
    for name in names:
        (root / plant_proofs.CATALOG / f"{name}.json").write_text(json.dumps(PLANTS["one"]))
    lab = Lab(root)
    lab.lasts = {f"{name} plant": 100 for name in names}
    grade(root, lab, *names)
    assert max(lab.sleeps) == 30
    pushes = [at for at, subject in zip(lab.pushed_at, lab.pushed, strict=True) if subject.endswith("plant")]
    assert {after - before for before, after in zip(pushes, pushes[1:], strict=False)} == {plant_grade.PUSH_PAUSE_S}


@pytest.mark.feature("lab-plants-one-clean-twin")
def test_the_command_names_each_result_and_is_red_for_one_uncaught_plant(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(root)
    lab = Lab(root)
    lab.wrong = {"two plant"}
    summary = tmp_path / "summary.md"
    arguments = ["--plant", "one", "two", "own", "--base", "HEAD", "--repository", REPOSITORY]
    assert plant_grade.main(arguments, {"GITHUB_STEP_SUMMARY": str(summary)}, lab.ports()) == 1
    said = capsys.readouterr()
    assert [json.loads(line)["plant"] for line in said.out.splitlines()] == ["one", "own"]
    assert said.err.startswith("two: two plant grade has the wrong verdict")
    rows = summary.read_text().splitlines()
    assert [row.split(" | ")[0] for row in rows] == ["| one", "| two", "| own"]
    assert rows[1].startswith("| two | not proven | two plant grade has the wrong verdict")
    assert {row.count("|") for row in rows} == {6}
