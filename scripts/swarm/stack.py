"""Park a stacked task on its pushed branch until its open dependencies merge."""

import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scripts.handoff import check as handoff_check
from scripts.handoff.resolve import Resolver
from scripts.swarm import git_https, naming
from scripts.swarm.ledger_client import LedgerClient, pass_state
from scripts.swarm.store import AgentRecord, RedisStore, SwarmError
from scripts.swarm_ledger import ledger_comments, ledger_kinds, task_dependencies

if TYPE_CHECKING:
    from scripts.tick.ports.contracts import SourceControl
    from scripts.tick.ports.source_control import ChangeRef, ChangeState

PORT_SECONDS = 60.0
PORT_ERRORS = (OSError, subprocess.SubprocessError, TimeoutError, ValueError, KeyError)
GITHUB = "https://github.com/"
READ_ONLY_NOTE = "Released its seat while it waits on {names}. The next engineer continues it from the recorded window."
LANDED_NEXT = "The next engineer finishes it from dev."
SSH_UNVERIFIED = ("Host key verification failed", "Permission denied (publickey")
WT_SCRIPT = Path(__file__).resolve().parents[2] / "profiles" / "package" / "skills" / "worktree" / "scripts" / "wt.sh"


def shell(argv: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return git_https.run(argv, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise SwarmError(f"{' '.join(argv[:2])} could not run: {exc}") from exc


def _out(argv: list[str], refused: str) -> str:
    done = shell(argv)
    if done.returncode != 0:
        raise SwarmError(f"{refused}: {done.stderr.strip()}")
    return done.stdout.strip()


def _published(git: list[str], remote: str) -> bool | None:
    head = _out([*git, "rev-parse", "HEAD"], "cannot read the worktree head")
    if remote and (remote == head or shell([*git, "merge-base", "--is-ancestor", "HEAD", remote]).returncode == 0):
        return True
    if _out([*git, "rev-list", "--count", "origin/dev..HEAD"], "cannot count the worktree commits") == "0":
        return False
    return None


def _pushed(branch: str) -> None:
    if not branch:
        raise SwarmError("the task records no branch; push it and run swarm branch before parking")
    listed = shell(["git", "ls-remote", "--heads", "origin", branch]).stdout.splitlines()
    remote = [line.split()[0] for line in listed if line.endswith(f"\trefs/heads/{branch}")]
    if _published(["git"], remote[0] if remote else "") is None:
        if not remote:
            raise SwarmError(f"branch {branch} is not on origin; push it first with git push -u origin {branch}")
        raise SwarmError(f"the worktree holds commits origin lacks; push {branch} first")
    if _out(["git", "status", "--porcelain"], "cannot inspect the worktree"):
        raise SwarmError(f"the worktree holds uncommitted changes; commit them and push {branch} first")


class Unpushed(SwarmError):
    """A worktree holds commits origin lacks: branch is the one a push would write and base the commit they follow."""

    def __init__(self, message: str, branch: str, base: str) -> None:
        super().__init__(message)
        self.branch = branch
        self.base = base


def pushed(root: Path, recorded: str = "") -> bool:
    git = ["git", "-C", str(root)]
    local = _out([*git, "branch", "--show-current"], "cannot read the worktree branch")
    upstream = _out(
        [*git, "for-each-ref", "--format=%(upstream:remotename) %(upstream:remoteref)", f"refs/heads/{local}"],
        "cannot read the worktree upstream",
    )
    remote_name, _, remote_ref = upstream.partition(" ")
    branch = remote_ref.removeprefix("refs/heads/") or recorded or local
    remote_name = remote_name or "origin"
    listed = shell([*git, "ls-remote", "--heads", remote_name, branch]).stdout.splitlines()
    remote = [line.split()[0] for line in listed if line.endswith(f"\trefs/heads/{branch}")]
    published = _published(git, remote[0] if remote else "")
    if published is None:
        target = branch if branch == local else f"HEAD:{branch}"
        raise Unpushed(
            f"the worktree {root} holds commits origin lacks; "
            f"push them with git -C {root} push -u {remote_name} {target} before blocking",
            branch,
            remote[0] if remote else "origin/dev",
        )
    return published


def worktree() -> str:
    top = _out(["git", "rev-parse", "--show-toplevel"], "cannot locate the worktree")
    common = _out(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], "cannot locate the repo")
    root = _out(["bash", str(WT_SCRIPT), "root"], "cannot locate the worktree root")
    if Path(top).resolve().parent != Path(root).resolve() / Path(common).parent.name:
        raise SwarmError(f"park and ready remove only a worktree wt.sh new made under {root}; {top} is not one")
    return top


def _issue_ready(row: dict[str, object], root: Path | None) -> None:
    """Refuse a park without a recorded issue when the repository takes issues."""
    from scripts.tick.deadline import Deadline

    if row.get("issue_url"):
        return
    provider = origin_source_control(root) if root else repository_source_control()
    try:
        has_issues = provider.issues_enabled(deadline=Deadline.after(PORT_SECONDS))
    except PORT_ERRORS as exc:
        raise SwarmError(f"cannot tell whether the repo has issues: {refusal(exc)}") from exc
    if has_issues:
        raise SwarmError("the repo has issues; open one and run swarm issue before parking")


def _open_dependencies(row: dict[str, Any], rows: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    blockers = [rows.get(d, {"id": d}) for d in row.get("depends_on") or []]
    open_ = [b for b in blockers if not b.get("done") and not task_dependencies.finished(b, row)]
    if not open_:
        raise SwarmError("the task has no open dependency to park on; finish it instead")
    return open_


def repo_key(url: str) -> str:
    scheme, sep, rest = url.partition("://")
    if not sep and ":" not in url.partition("/")[0]:
        return url.rstrip("/").removesuffix(".git")
    host, slash, path = (rest if sep else url).partition("/")
    rest = host.rpartition("@")[2].replace(":", "/", 1) + slash + path
    return rest.rstrip("/").lower().removesuffix(".git")


def origin_key(repo: str) -> str:
    try:
        return repo_key(shell(["git", "-C", repo, "remote", "get-url", "origin"]).stdout.strip())
    except SwarmError:
        return ""


def public_url(url: str) -> str:
    scheme, sep, rest = url.partition("://")
    if not sep:
        return url
    host, slash, path = rest.partition("/")
    user, at, place = host.rpartition("@")
    kept = f"{user.partition(':')[0]}@" if at and not scheme.lower().startswith("http") else ""
    return f"{scheme}://{kept}{place}{slash}{path}"


def _foreign(open_: list[dict[str, Any]], root: Path | None = None) -> list[dict[str, Any]]:
    marked = [b for b in open_ if b.get("branch") and b.get("branch_repo")]
    if not marked:
        return []
    git = ["git", "-C", str(root)] if root else ["git"]
    home = repo_key(_out([*git, "remote", "get-url", "origin"], "cannot read the origin url"))
    return [b for b in marked if repo_key(b["branch_repo"]) != home]


def source_control(url: str) -> "tuple[SourceControl, ChangeRef]":
    """Return the source control port and the change reference a pull request or issue url names."""
    from scripts.tick.adapters.github import GitHubSourceControl
    from scripts.tick.ports.source_control import ChangeRef

    if not url.startswith(GITHUB):
        raise ValueError(f"{url} is not a GitHub pull request or issue url")
    owner, name, _, number = url.removeprefix(GITHUB).split("/")[:4]
    return GitHubSourceControl(f"{owner}/{name}", Path.cwd(), "dev"), ChangeRef(f"{owner}/{name}", int(number))


def change(url: str, refused: str) -> "ChangeState":
    """Read one change through the source control port, refusing with a swarm error it cannot answer."""
    from scripts.tick.deadline import Deadline

    try:
        provider, reference = source_control(url)
        return provider.change(reference, deadline=Deadline.after(PORT_SECONDS))
    except subprocess.CalledProcessError as exc:
        raise SwarmError(f"{refused}: {(exc.stderr or '').strip()}") from exc
    except PORT_ERRORS as exc:
        raise SwarmError(f"{refused}: {exc}") from exc


def login_source_control() -> "SourceControl":
    """Return the source control port for reads that belong to the login rather than one repository."""
    from scripts.tick.adapters.github import GitHubSourceControl

    return GitHubSourceControl("", Path.cwd(), "dev")


def repository_source_control() -> "SourceControl":
    """Return the source control port for the repository the current checkout's origin names."""
    from scripts.tick.adapters.github import GitHubSourceControl

    origin = repo_key(_out(["git", "remote", "get-url", "origin"], "cannot read the repo origin"))
    return GitHubSourceControl(origin.removeprefix("github.com/"), Path.cwd(), "dev")


def origin_source_control(root: Path) -> "SourceControl":
    """Return the source control port for the repository a checkout's origin names, run from that checkout."""
    from scripts.tick.adapters.github import GitHubSourceControl

    return GitHubSourceControl(origin_key(str(root)).removeprefix("github.com/"), root, "dev")


def located_source_control(repo: str) -> "SourceControl":
    """Return the source control port of a repository given as a checkout path or as an owner and name."""
    from scripts.tick.adapters.github import GitHubSourceControl

    if Path(repo).is_absolute():
        return origin_source_control(Path(repo))
    return GitHubSourceControl(repo, Path.cwd(), "dev")


def refusal(exc: Exception) -> str:
    """Return the words a failed port call gives: the provider's error output, else the exception text."""
    if isinstance(exc, subprocess.CalledProcessError):
        return (exc.stderr or "").strip()
    return str(exc)


def _comment(url: str, body: str) -> None:
    """Post a comment on the issue through the source control port, refusing with a swarm error on failure."""
    from scripts.tick.deadline import Deadline

    try:
        provider, reference = source_control(url)
        provider.comment(reference, body, deadline=Deadline.after(PORT_SECONDS))
    except PORT_ERRORS as exc:
        raise SwarmError(f"could not comment on the issue: {refusal(exc)}") from exc


def _merged_into_dev(dep: dict[str, object]) -> bool:
    url = str(dep.get("pr_url") or "")
    if not url:
        return False
    if ledger_kinds.COMMIT_LINK.fullmatch(url):
        return _commit_on_dev(url)
    pull = change(url, "cannot read the dependency pull request")
    return pull.merged and pull.base == "dev"


def _commit_on_dev(url: str) -> bool:
    from scripts.swarm import ledger_events

    message = ledger_events.landed(url)
    if message is None:
        raise SwarmError(f"cannot read the dependency commit {url} from GitHub; run swarm park again when it answers")
    return bool(message)


def https_url(url: str) -> str:
    scheme, sep, rest = url.partition("://")
    if sep:
        if scheme.lower() not in ("ssh", "git+ssh"):
            return ""
        host, _, path = rest.partition("/")
        host = host.rpartition("@")[2].partition(":")[0]
    else:
        host, colon, path = url.partition(":")
        if not colon or "/" in host:
            return ""
        host = host.rpartition("@")[2]
    path = path.lstrip("/")
    return f"https://{host}/{path}" if host and path else ""


def _over_https(git: list[str], error: str, url_of, refspec: str, refused: str) -> None:
    if not any(mark in error for mark in SSH_UNVERIFIED):
        raise SwarmError(f"{refused}: {error}")
    try:
        https = https_url(url_of())
    except SwarmError as exc:
        raise SwarmError(f"{refused}: {error}; {exc}") from exc
    if not https:
        raise SwarmError(f"{refused}: {error}")
    try:
        retry = shell(["env", "GIT_TERMINAL_PROMPT=0", *git, "fetch", "--", https, refspec])
    except SwarmError as exc:
        raise SwarmError(f"{refused}: {error}; over {https}: {exc}") from exc
    if retry.returncode != 0:
        raise SwarmError(f"{refused}: {error}; over {https}: {retry.stderr.strip()}")


def _fetch_origin(git: list[str], branch: str, refused: str) -> None:
    first = shell([*git, "fetch", "origin", *([branch] if branch else [])])
    if first.returncode != 0:
        refspec = f"+refs/heads/{branch or '*'}:refs/remotes/origin/{branch or '*'}"
        _over_https(git, first.stderr.strip(), lambda: _origin_url(git), refspec, refused)


def _origin_url(git: list[str]) -> str:
    return shell([*git, "remote", "get-url", "origin"]).stdout.strip()


def _abandoned(dep: dict[str, object], branch: str) -> bool:
    """Tell whether origin answers that it does not hold the branch a dependency records."""
    listed = shell(["git", "ls-remote", "--heads", "origin", branch])
    return listed.returncode == 0 and not any(
        line.endswith(f"\trefs/heads/{branch}") for line in listed.stdout.splitlines()
    )


def _base_of(dep: dict[str, object], foreign: list[dict[str, object]]) -> str:
    branch = str(dep["branch"])
    if _merged_into_dev(dep) or dep in foreign or _abandoned(dep, branch):
        return _dev_base()
    _fetch_origin(["git"], branch, f"cannot fetch {branch}")
    return _out(["git", "merge-base", "HEAD", f"origin/{branch}"], f"{branch} shares no history")


def _dev_base():
    _fetch_origin(["git"], "dev", "cannot fetch dev")
    return _out(["git", "merge-base", "HEAD", "origin/dev"], "the task shares no history with dev")


def _stacked_base(open_, foreign):
    bases = [_base_of(b, foreign) for b in open_ if b.get("branch")] or [_dev_base()]
    return max(bases, key=lambda sha: int(_out(["git", "rev-list", "--count", sha], f"cannot count {sha}")))


def _blocker(dep, foreign):
    if not dep.get("branch"):
        return dep["id"]
    where = f" in {dep['branch_repo']}" if dep in foreign else ""
    return f"{dep['id']} (`{dep['branch']}`{where})"


def _issue_body(
    row: dict[str, Any], open_: list[dict[str, Any]], base: str, foreign: list[dict[str, Any]], landed: bool
) -> str:
    blockers = ", ".join(_blocker(b, foreign) for b in open_)
    ends = "merges" if any(b.get("branch") for b in open_) else "is done"
    if landed:
        return f"Landed on dev as `{base}` and parked until {blockers} {ends}. {LANDED_NEXT}"
    return (
        f"Parked on branch `{row['branch']}` until {blockers} {ends}. Stacked base `{base}`. "
        "The next engineer restacks it onto dev and finishes it."
    )


def _ledger_note(open_: list[dict[str, Any]], landed: bool) -> str:
    names = " and ".join(b.get("title") or "its dependency" for b in open_)
    parked = "Landed on dev and parked" if landed else "Parked on its branch"
    following = LANDED_NEXT if landed else "The next engineer restacks it onto dev and finishes it."
    note = f"{parked} until {names} is done. {following}"
    if not ledger_comments.problems(note, "comment"):
        return note
    return f"{parked} until every open dependency is done. {following}"


def _landing(root: Path, row: dict[str, Any]) -> str:
    """The commit on dev of the repository at root a task landed by: the one its link gives, else the newest since the
    task was added that names the task or its issue, else the head of dev for a merged pull request."""
    from scripts.swarm import done_gate

    url = str(row.get("pr_url") or "")
    if url and not _merged_into_dev(row):
        return ""
    if ledger_kinds.COMMIT_LINK.fullmatch(url):
        return url.rpartition("/")[2]
    git, site = ["git", "-C", str(root)], origin_key(str(root))
    _fetch_origin(git, "dev", "cannot fetch dev")
    names = [row["id"], *([f"#{row['issue_url'].rpartition('/')[2]}"] if row.get("issue_url") else [])]
    wanted = ["--fixed-strings", *(f"--grep={name}" for name in names)]
    log = _out([*git, "log", "-z", "--format=%H %ct %B", *wanted, "origin/dev"], "cannot read the commits of dev")
    commits = (entry.split(" ", 2) for entry in log.split("\0") if entry)
    added_s = (row.get("added_at") or 0) // 1000
    young = ((sha, message) for sha, at, message in commits if int(at) >= added_s)
    named = next((sha for sha, message in young if done_gate.names_task(row, message, site)), "")
    return named if named or not url else _out([*git, "rev-parse", "origin/dev"], "cannot resolve origin/dev")


def _refuse_left_branches(git: list[str], row: dict[str, Any], agent: AgentRecord) -> None:
    own = naming.plain(agent.name)
    names = [f"refs/heads/{name}" for name in (row.get("branch"), own, f"{own}-[0-9]*") if name]
    refs = _out([*git, "for-each-ref", "--format=%(refname)", *names], "cannot list the task branches")
    for ref in refs.splitlines():
        if _out([*git, "rev-list", "--count", ref, "--not", "--remotes=origin"], f"cannot count {ref}") != "0":
            raise SwarmError(f"branch {ref.removeprefix('refs/heads/')} holds commits origin lacks; push it first")


def _landed(row: dict[str, Any], agent: AgentRecord, repo: str) -> tuple[Path, str] | None:
    """The repository and the commit on dev of a landed task that left no worktree on this machine. None leaves the park
    to the checks of the current folder: a linked worktree, or a task none of whose repositories is here."""
    from scripts.swarm import publish

    if not row or publish.current_worktree():
        return None
    if row.get("pr_url") and not publish.task_repositories(repo, row):
        repo = str(publish.repository_root(Path.cwd()))
    repositories = publish.task_repositories(repo, row)
    if not repositories:
        return None
    if left := next(publish.task_worktrees(repo, row, agent), None):
        raise SwarmError(f"the task worktree {left[2]} is still there; run park from inside it")
    gits = [(root, ["git", "-C", str(root)]) for root in repositories]
    found = next(((root, commit) for root, _ in gits if (commit := _landing(root, row))), None)
    if not found:
        raise SwarmError(
            "the task has no worktree on this machine and dev holds no commit that names the task or its issue; "
            "cut a worktree from its pushed branch with swarm prepare and park from inside it"
        )
    for _, git in gits:
        _refuse_left_branches(git, row, agent)
    return found


def landing_link(row: dict[str, Any], agent: AgentRecord, repo: str) -> str:
    """The link of the commit on dev the task ``row`` landed by, '' when dev names none in a repository found here.
    Refuses while a worktree of the task holds work dev lacks or a branch of it holds commits origin lacks."""
    from scripts.swarm import publish

    links: list[str] = []
    for root in publish.task_repositories(repo, row):
        git = ["git", "-C", str(root)]
        if commit := _landing(root, row):
            links.append(f"https://{origin_key(str(root))}/commit/{commit}")
        _refuse_left_branches(git, row, agent)
    for root, _, top in publish.task_worktrees(repo, row, agent):
        _fetch_origin(["git", "-C", str(root)], "dev", "cannot fetch dev")
        git = ["git", "-C", str(top)]
        ahead = _out([*git, "rev-list", "--count", "origin/dev..HEAD"], "cannot count the worktree commits")
        if ahead != "0" or _out([*git, "status", "--porcelain"], "cannot inspect the worktree"):
            raise SwarmError(f"the worktree {top} holds work dev lacks")
    recorded = str(row.get("pr_url") or "")
    return recorded if links and ledger_kinds.COMMIT_LINK.fullmatch(recorded) else next(iter(links), "")


def park(
    store: RedisStore, slug: str, agent: AgentRecord, text: str, ledger: LedgerClient, repo: str
) -> tuple[dict[str, Any], str]:
    state = pass_state(ledger, slug)
    rows = {t["id"]: t for t in state["tasks"]}
    row = rows.get(agent.task) or {}
    if ledger_kinds.read_only(row):
        return park_read_only(store, slug, agent, text, ledger, rows), ""
    root, commit = _landed(row, agent, repo) or (None, "")
    top = ""
    if not commit:
        _pushed(str(row.get("branch") or ""))
        top = worktree()
    _issue_ready(row, root)
    open_ = _open_dependencies(row, rows)
    found = handoff_check.problems(text, Resolver(slug, store.redis, ledger.item))
    if found:
        raise SwarmError(handoff_check.refusal(found))
    foreign = _foreign(open_, root)
    base = commit or _stacked_base(open_, foreign)
    ledger.comment(slug, agent.task, _ledger_note(open_, bool(commit)), by=agent.name)
    if row.get("issue_url"):
        body = _issue_body(row, open_, base, foreign, bool(commit))
        _comment(row["issue_url"], body)
    repos = {}
    for dep in foreign:
        repos.setdefault(repo_key(dep["branch_repo"]), dep["branch_repo"])
    fields = {"parked_on": [b["id"] for b in open_], "stacked_base": base, "parked_repos": list(repos.values())}
    if not row.get("branch"):
        fields["branch"] = naming.plain(agent.name)
    ledger.update_task(slug, agent.task, fields, by=agent.name)
    return fields, top


def _read_only_note(open_):
    note = READ_ONLY_NOTE.format(names=" and ".join(b.get("title") or "its dependency" for b in open_))
    return note if not ledger_comments.problems(note, "comment") else READ_ONLY_NOTE.format(names="its dependencies")


def park_read_only(
    store: RedisStore, slug: str, agent: AgentRecord, text: str, ledger: LedgerClient, rows: dict
) -> dict:
    row = rows[agent.task]
    deps = row.get("depends_on") or []
    open_ = [rows.get(d, {"id": d}) for d in deps if not task_dependencies.finished(rows.get(d, {}), row)]
    if not open_:
        raise SwarmError("the task waits on no open dependency; finish it, or hand it off for its window")
    found = handoff_check.problems(text, Resolver(slug, store.redis, ledger.item))
    if found:
        raise SwarmError(handoff_check.refusal(found))
    ledger.comment(slug, agent.task, _read_only_note(open_), by=agent.name)
    fields = {"parked_on": [b["id"] for b in open_]}
    ledger.update_task(slug, agent.task, fields, by=agent.name)
    return fields


def remove_worktree(top: str) -> str:
    refused = f"the task is parked and its seat handed off, but wt.sh done could not remove {top}"
    _out(["bash", str(WT_SCRIPT), "done", Path(top).name, "--repo", top, "--pushed"], refused)
    return top


def _restack_branch() -> str:
    branch = _out(["git", "symbolic-ref", "--quiet", "--short", "HEAD"], "restack needs a task worktree branch")
    if branch in ("dev", "main", "master", "v1"):
        raise SwarmError("restack needs a task worktree branch")
    if _out(["git", "status", "--porcelain"], "cannot inspect the worktree"):
        raise SwarmError("restack needs a clean worktree")
    return branch


def _drop_join(saved: dict[str, Any], context: list[str]) -> None:
    """Undo the pull request join of a restack that failed after it, so the retry replays no predecessor commit."""
    if saved.get("context") != context:
        return
    parents = _out(["git", "rev-list", "--parents", "--max-count=1", "HEAD"], "cannot read the head commit").split()[1:]
    joined = len(parents) == 2 and parents[1] == saved.get("parked")
    if joined and shell(["git", "diff", "--quiet", "HEAD^1", "HEAD"]).returncode == 0:
        _out(["git", "reset", "--keep", "HEAD^1"], "cannot undo the pull request join")


def _restack_base(row: dict, context: list[str]) -> tuple[str, Path]:
    path = Path(_out(["git", "rev-parse", "--git-path", "agentihooks-restack.json"], "cannot locate restack state"))
    saved = json.loads(path.read_text()) if path.exists() else {}
    _drop_join(saved, context)
    ref = f"refs/remotes/origin/{row.get('branch', '')}"
    if shell(["git", "show-ref", "--verify", "--quiet", ref]).returncode != 0:
        ref = f"refs/heads/{row.get('branch', '')}"
    base = _out(
        ["git", "rev-parse", "--verify", "--end-of-options", f"{row['stacked_base']}^{{commit}}"],
        "cannot resolve the stacked base",
    )
    base = _completed(base)
    if (
        shell(["git", "merge-base", "--is-ancestor", base, "HEAD"]).returncode == 0
        and row.get("branch")
        and shell(["git", "merge-base", "--is-ancestor", ref, "HEAD"]).returncode == 0
    ):
        onto = _out(["git", "rev-parse", "origin/dev"], "cannot resolve origin/dev")
        parked = _out(["git", "rev-parse", ref], "cannot resolve the parked branch")
        path.write_text(json.dumps({"context": context, "onto": onto, "parked": parked}))
        return base, path
    if (
        saved.get("context") == context
        and shell(["git", "merge-base", "--is-ancestor", saved["onto"], "HEAD"]).returncode == 0
    ):
        return saved["onto"], path
    raise SwarmError("the stacked base is not in this branch; use a worktree cut from the parked branch")


def _contains(candidate: str, base: str) -> bool:
    merged = shell(["git", "merge-tree", "--write-tree", candidate, base])
    return merged.returncode == 0 and merged.stdout.strip() == _out(
        ["git", "rev-parse", f"{candidate}^{{tree}}"], "cannot resolve the completed rebase tree"
    )


def _completed(base: str) -> str:
    """Return the dev commit containing completed dependency work after a manual rebase."""
    landed = _out(["git", "merge-base", "HEAD", "origin/dev"], "the task shares no history with dev")
    if shell(["git", "merge-base", "--is-ancestor", base, landed]).returncode == 0:
        return landed
    if shell(["git", "merge-base", "--is-ancestor", base, "HEAD"]).returncode == 0:
        return base
    if _contains(landed, base):
        return landed
    fork = _out(["git", "merge-base", base, landed], "the stacked base shares no history with dev")
    changed = shell(["git", "diff", "--name-only", "-z", fork, base])
    if changed.returncode != 0:
        raise SwarmError(f"cannot list dependency files: {changed.stderr.strip()}")
    history = _out(
        [
            "git",
            "--literal-pathspecs",
            "rev-list",
            f"{fork}..{landed}",
            "--",
            *changed.stdout.removesuffix("\0").split("\0"),
        ],
        "cannot read completed dependency history",
    )
    for candidate in history.splitlines():
        if _contains(candidate, base):
            return landed
    return base


def _rebase(base: str) -> None:
    done = shell(["git", "rebase", "--onto", "origin/dev", base])
    if done.returncode != 0:
        files = _out(["git", "diff", "--name-only", "--diff-filter=U"], "cannot list conflicted files")
        raise SwarmError(
            f"restack failed: {done.stderr.strip()}\nConflicted files:\n{files}\n"
            "Resolve the files, run git rebase --continue, then run swarm restack again."
        )


def _pull_request_branch(root: Path, row: dict[str, Any], state: Path) -> str:
    from . import publish

    branch = str(row.get("branch", ""))
    remote = _origin_url(["git"])
    head = publish.publish_queue.open_head(remote, str(row.get("pr_url", ""))) or publish.continued(root, row, branch)
    if head != branch:
        return ""
    tip = _out(["git", "rev-parse", f"origin/{branch}"], "cannot resolve the pull request branch")
    if json.loads(state.read_text()).get("parked") != tip:
        raise SwarmError(
            f"the pull request branch {branch} changed during the restack; use a worktree cut from it again"
        )
    return branch


def _keep_pull_branch(pull: str) -> None:
    if not pull:
        shell(["git", "branch", "--unset-upstream"])
        return
    _out(["git", "merge", "--strategy=ours", "--no-edit", f"origin/{pull}"], "cannot join the pull request branch")
    _out(["git", "branch", f"--set-upstream-to=origin/{pull}"], "cannot track the pull request branch")


def restack(slug: str, agent: AgentRecord, ledger: LedgerClient) -> dict:
    rows = {t["id"]: t for t in pass_state(ledger, slug)["tasks"]}
    row = rows.get(agent.task) or {}
    if not row.get("parked_on") or not row.get("stacked_base"):
        raise SwarmError("this task has no parked work with a stacked base")
    if not all(task_dependencies.finished(rows.get(dep, {}), row) for dep in row["parked_on"]):
        raise SwarmError("this task still has an unfinished parked dependency")
    branch = _restack_branch()
    _fetch_origin(["git"], "", "cannot fetch origin")
    base, path = _restack_base(row, [slug, agent.task, branch, row["stacked_base"]])
    from . import publish

    root = Path(_out(["git", "rev-parse", "--show-toplevel"], "cannot locate the worktree"))
    pull = _pull_request_branch(root, row, path)
    _rebase(base)
    _keep_pull_branch(pull)
    fields = {"parked_on": []}
    checkout = {**publish.checkout_fields(root), **({"branch": pull} if pull else {})}
    update = {**fields, **publish.branch_record(checkout, publish.repository_root(root), row)}
    ledger.update_task(slug, agent.task, update, by=agent.name)
    path.unlink()
    return fields
