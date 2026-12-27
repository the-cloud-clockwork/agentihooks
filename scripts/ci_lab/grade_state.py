"""What the CI lab scheduler keeps of a grade: the flags and plan it is framed with, its state and the slot of each of
its units."""

from collections.abc import Mapping
from dataclasses import dataclass, field

from scripts.ci_lab.units import Unit

__all__ = ["Flags", "Plan", "Slot", "State"]


@dataclass(frozen=True)
class Flags:
    """The Gate — Required step's inputs besides the jobs, as the workflow passes them: true, false or empty."""

    mutation: str = "false"
    inline: str = "false"
    kind: str = "false"
    reused: str = "false"


@dataclass(frozen=True)
class Plan:
    """How to grade one head: the tree and grader revision it reads, the units of each gate, the jobs the tier skips,
    the job outputs and flags the `Gate — Required` rules read, the dev commit of the dependency manifest its test
    units are keyed on, empty when it keys none, the authoritative gates a hotfix or pull request grade runs no unit
    of, each posted as a skipped check, the gates the grader's delivery.yaml lists as authoritative for the head's
    class, the merge base of the head and its base that its static units diff against, empty when the base is
    that merge base, the test merge GitHub built for the pull request the plan grades, empty when the request
    named none or none was resolved, whether its required check posts as `Gate — Required`, the base's steps it
    leaves out because the graded commit removed them with their scripts, the steps only GitHub's own run grades,
    the jobs of the Tests workflow it holds no unit of, each with whether the gate needs it, how many test files of
    the tree got a unit because the manifest names none of their tests, and the stored copy of the test times its
    test units were cut with, empty when it cuts none."""

    tree: str
    grader: str
    gates: Mapping[str, tuple[Unit, ...]]
    skipped: frozenset[str] = frozenset()
    outputs: Mapping[str, Mapping[str, str]] = field(default_factory=dict[str, Mapping[str, str]])
    flags: Flags = Flags()
    manifest: str = ""
    idle: frozenset[str] = frozenset()
    authoritative: frozenset[str] = frozenset()
    merge_base: str = ""
    graded_commit: str = ""
    required: tuple[str, ...] = ()
    posts_gate: bool = False
    left_out: tuple[str, ...] = ()
    elsewhere: tuple[str, ...] = ()
    ungraded: Mapping[str, bool] = field(default_factory=dict[str, bool])
    unlisted: int = 0
    times: str = ""


@dataclass
class Slot:
    """One unit of a grade: the job grading it, if any, its outcome once final, whether a worker started it,
    whether it waits for the day's budget to admit it to the queue and whether it passed only on its retry."""

    kind: str
    key: str
    members: list[str]
    job: str = ""
    outcome: str = ""
    started: bool = False
    held: bool = False
    manifest_digest: str = ""
    flaky: bool = False


@dataclass
class State:
    """A grade's state: what it grades, its units by gate, whether a newer head superseded it, what it posted, the
    id of each check run it posted, the grade ref a lab remote push wrote its head to, if any, the dev commit of the
    dependency manifest its test units are keyed on, if any, the authoritative gates it runs no unit of, the gates it
    posts as lab/<gate> rather than lab-shadow/<gate>, the clock before which it posts nothing after GitHub refused
    one of its posts, the merge base of its head and base that a worker checks out as its base, empty when the
    base is that merge base, the test merge GitHub built for a pull request grade, empty when it named none or none
    was resolved, whether such a grade gave up waiting for one and graded the bare head against its event base
    instead, its pull request number, 0 for every other grade, how many tries of its own merge resolution a
    required-frame regrade of it has spent across passes, kept at 0 once a merge resolves, the graded dev revision a
    promotion to main carries, whether its required check posts as `Gate — Required`, its failed expansion,
    the packages the lab's cache lacks when it was refused for them, which try to load them that refusal asked, the
    conclusion and refusal text of each completed check run GitHub answered as invalid, when a gate run asked for it,
    0 for every other grade, when it started, once a gate's grade closed, the seconds each part of it took, the
    steps of its base it leaves out, the steps only GitHub's own run grades, the jobs of the Tests workflow it holds
    no unit of, each with whether the gate needs it, how many test files it added that its manifest does not name,
    and the stored copy of the test times its test units were cut with, empty when it cut none or was stored before
    grades named it."""

    run: str
    repo: str
    head: str
    base: str
    tier: int
    lane: str
    tree: str
    grader: str
    flags: Flags
    outputs: dict[str, dict[str, str]]
    skipped: list[str]
    gates: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    units: dict[str, Slot] = field(default_factory=dict[str, Slot])
    superseded: bool = False
    conclusion: str = ""
    posted: dict[str, list[str | None]] = field(default_factory=dict[str, list[str | None]])
    runs: dict[str, int] = field(default_factory=dict[str, int])
    ref: str = ""
    manifest: str = ""
    idle: list[str] = field(default_factory=list[str])
    authoritative: list[str] = field(default_factory=list[str])
    hold: int = 0
    merge_base: str = ""
    graded_commit: str = ""
    merge_fallback: bool = False
    required: list[str] = field(default_factory=list[str])
    pull_number: int = 0
    unmerged: int = 0
    promotion: str = ""
    posts_gate: bool = False
    error: str = ""
    refusal: str = ""
    loading: int = 0
    refused_checks: dict[str, dict[str, str]] = field(default_factory=dict[str, dict[str, str]])
    asked_ms: int = 0
    started_ms: int = 0
    timing: dict[str, int] = field(default_factory=dict[str, int])
    left_out: list[str] = field(default_factory=list[str])
    elsewhere: list[str] = field(default_factory=list[str])
    ungraded: dict[str, bool] = field(default_factory=dict[str, bool])
    unlisted: int = 0
    times: str = ""
