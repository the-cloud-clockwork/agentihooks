import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import pytest

WT = Path(__file__).resolve().parents[1] / "profiles" / "package" / "skills" / "worktree" / "scripts" / "wt.sh"
BASH = shutil.which("bash")

ISOLATED_TOOLS = ["git", "basename", "dirname", "mkdir", "awk", "rmdir", "df", "mktemp"]


def _isolated_bin(dest):
    dest.mkdir(parents=True, exist_ok=True)
    for name in ISOLATED_TOOLS:
        real = shutil.which(name)
        assert real, f"required tool not found: {name}"
        os.symlink(real, dest / name)
    return dest


def _age(worktree, seconds):
    stamp = int(time.time() - seconds)
    admin = Path((worktree / ".git").read_text().split(":", 1)[1].strip())
    log = admin / "logs" / "HEAD"
    lines = []
    for line in log.read_text().splitlines():
        header, _, message = line.partition("\t")
        identity, _, zone = header.rsplit(" ", 2)
        lines.append(f"{identity} {stamp} {zone}\t{message}\n")
    log.write_text("".join(lines))
    for item in (admin / "index", admin / "HEAD", log):
        os.utime(item, (stamp, stamp))


def _git(repo, *args, env=None):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


class WtBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wt-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        root = Path(self.tmp)

        gitenv = dict(os.environ)
        gitenv.update(
            {
                "GIT_AUTHOR_NAME": "Test",
                "GIT_AUTHOR_EMAIL": "test@example.com",
                "GIT_COMMITTER_NAME": "Test",
                "GIT_COMMITTER_EMAIL": "test@example.com",
                "HOME": str(root / "home"),
            }
        )
        (root / "home").mkdir()

        seed = root / "seed"
        _git(root, "init", "--quiet", "-b", "dev", str(seed), env=gitenv)
        (seed / "README.md").write_text("seed\n")
        _git(seed, "add", "README.md", env=gitenv)
        _git(seed, "commit", "--quiet", "-m", "initial", env=gitenv)

        self.origin = root / "origin.git"
        _git(root, "init", "--quiet", "--bare", str(self.origin), env=gitenv)
        _git(seed, "remote", "add", "origin", str(self.origin), env=gitenv)
        _git(seed, "push", "--quiet", "origin", "dev", env=gitenv)
        _git(self.origin, "symbolic-ref", "HEAD", "refs/heads/dev", env=gitenv)

        self.primary = root / "primary"
        _git(root, "clone", "--quiet", str(self.origin), str(self.primary), env=gitenv)
        _git(self.primary, "checkout", "--quiet", "dev", env=gitenv)

        self.worktree_root = root / "worktrees"
        self.bin = _isolated_bin(root / "bin")
        self.env = {
            "PATH": str(self.bin),
            "HOME": str(root / "home"),
            "WORKTREE_ROOT": str(self.worktree_root),
            "WT_MIN_FREE_GB": "0",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        self.gitenv = gitenv

    def run_wt(self, *args):
        return subprocess.run(
            [BASH, str(WT), *args],
            cwd=str(self.primary),
            env=self.env,
            capture_output=True,
            text=True,
        )

    def branch_of(self, path):
        return subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            env=self.gitenv,
        ).stdout.strip()

    def branch_exists(self, name):
        return (
            subprocess.run(
                ["git", "-C", str(self.primary), "show-ref", "--verify", "--quiet", f"refs/heads/{name}"],
                env=self.gitenv,
            ).returncode
            == 0
        )


class New(WtBase):
    def test_new_creates_worktree_on_branch_and_prints_path(self):
        result = self.run_wt("new", "feature-x", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        dest = Path(result.stdout.strip())
        self.assertEqual(dest, self.worktree_root / "primary" / "feature-x")
        self.assertTrue(dest.is_dir())
        self.assertEqual(self.branch_of(dest), "feature-x")

    def test_new_refuses_protected_names(self):
        for name in ("dev", "main", "master"):
            result = self.run_wt("new", name, "--repo", str(self.primary))
            self.assertNotEqual(result.returncode, 0, name)
            self.assertIn("protected branch name", result.stderr)


class Ls(WtBase):
    def test_ls_lists_the_new_worktree(self):
        created = self.run_wt("new", "list-me", "--repo", str(self.primary))
        dest = created.stdout.strip()
        result = self.run_wt("ls", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(dest, result.stdout)
        self.assertIn("list-me", result.stdout)


class Done(WtBase):
    def _new(self, name):
        return Path(self.run_wt("new", name, "--repo", str(self.primary)).stdout.strip())

    def test_done_refuses_a_dirty_worktree(self):
        dest = self._new("dirty-one")
        (dest / "scratch.txt").write_text("uncommitted\n")
        result = self.run_wt("done", "dirty-one", "--repo", str(self.primary))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("uncommitted changes", result.stderr)
        self.assertTrue(dest.is_dir())

    def test_done_force_removes_a_dirty_worktree(self):
        dest = self._new("dirty-two")
        (dest / "scratch.txt").write_text("uncommitted\n")
        result = self.run_wt("done", "dirty-two", "--repo", str(self.primary), "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dest.exists())

    def test_done_deletes_branch_already_merged_into_dev(self):
        dest = self._new("merged-one")
        result = self.run_wt("done", "merged-one", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dest.exists())
        self.assertFalse(self.branch_exists("merged-one"))
        self.assertIn("and branch merged-one", result.stdout)

    def test_done_keeps_an_unmerged_branch_without_gh(self):
        dest = self._new("unmerged-one")
        (dest / "new-file.txt").write_text("extra\n")
        _git(dest, "add", "new-file.txt", env=self.gitenv)
        _git(dest, "commit", "--quiet", "-m", "extra commit", env=self.gitenv)
        result = self.run_wt("done", "unmerged-one", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dest.exists())
        self.assertTrue(self.branch_exists("unmerged-one"))
        self.assertIn("kept", result.stderr)

    def test_done_preserves_an_open_pull_request_worktree_until_the_queue_lands(self):
        dest = self._new("queue-one")
        state = Path(self.tmp) / "pr-state"
        state.write_text("open")
        gh = self.bin / "gh"
        gh.write_text(
            f"#!{BASH}\nset -euo pipefail\n"
            f'current="$(<"{state}")"\n'
            'if [[ "$current" != merged && ( "$*" == *"--state all"* || "$current" != closed ) ]]; then\n'
            '  echo "https://github.com/o/r/pull/9"\n'
            "fi\n"
        )
        gh.chmod(0o755)
        for value in ("open", "dropped", "closed"):
            state.write_text(value)
            result = self.run_wt("done", "queue-one", "--repo", str(self.primary))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("not merged", result.stderr)
            self.assertTrue(dest.is_dir())
            self.assertEqual(self.branch_of(dest), "queue-one")
            self.assertTrue(self.branch_exists("queue-one"))
        state.write_text("merged")
        result = self.run_wt("done", "queue-one", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dest.exists())
        self.assertFalse(self.branch_exists("queue-one"))

    def test_done_deletes_the_remote_branch_only_after_the_pull_request_merges(self):
        dest = self._new("remote-queue")
        _git(dest, "commit", "--quiet", "--allow-empty", "-m", "queued work", env=self.gitenv)
        _git(dest, "push", "--quiet", "-u", "origin", "remote-queue", env=self.gitenv)
        state = Path(self.tmp) / "remote-pr-state"
        gh = self.bin / "gh"
        gh.write_text(
            f"#!{BASH}\nset -euo pipefail\n"
            f'current="$(<"{state}")"\n'
            'if [[ "$current" == missing ]]; then exit 0; fi\n'
            'if [[ "$current" == merged ]]; then\n'
            '  echo "MERGED"\n'
            "else\n"
            '  echo "https://github.com/o/r/pull/9"\n'
            "fi\n"
        )
        gh.chmod(0o755)
        for value in ("queued", "open", "closed", "missing"):
            state.write_text(value)
            result = self.run_wt("done", "remote-queue", "--repo", str(self.primary), "--force")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("merged", result.stderr)
            self.assertTrue(dest.is_dir())
            self.assertTrue(self.branch_exists("remote-queue"))
            self.assertEqual(
                subprocess.run(
                    ["git", "-C", str(self.origin), "show-ref", "--verify", "--quiet", "refs/heads/remote-queue"],
                    env=self.gitenv,
                ).returncode,
                0,
            )
        state.write_text("merged")
        result = self.run_wt("done", "remote-queue", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dest.exists())
        self.assertFalse(self.branch_exists("remote-queue"))
        self.assertNotEqual(
            subprocess.run(
                ["git", "-C", str(self.origin), "show-ref", "--verify", "--quiet", "refs/heads/remote-queue"],
                env=self.gitenv,
            ).returncode,
            0,
        )

    def test_done_keeps_the_worktree_when_github_cannot_read_its_pull_request(self):
        dest = self._new("queue-unknown")
        gh = self.bin / "gh"
        gh.write_text(f"#!{BASH}\nset -euo pipefail\nexit 1\n")
        gh.chmod(0o755)
        result = self.run_wt("done", "queue-unknown", "--repo", str(self.primary))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot read", result.stderr)
        self.assertTrue(dest.is_dir())
        self.assertTrue(self.branch_exists("queue-unknown"))

    def test_done_keeps_a_published_worktree_when_github_cli_is_missing_even_with_force(self):
        dest = self._new("queue-no-gh")
        _git(dest, "push", "--quiet", "-u", "origin", "queue-no-gh", env=self.gitenv)
        for flags in ((), ("--force",)):
            result = self.run_wt("done", "queue-no-gh", "--repo", str(self.primary), *flags)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("cannot verify", result.stderr)
            self.assertTrue(dest.is_dir())
            self.assertTrue(self.branch_exists("queue-no-gh"))

    def _published_with_pull_requests(self, name, pulls):
        jq = shutil.which("jq")
        if not jq:
            self.skipTest("jq is required to evaluate the gh query")
        dest = self._new(name)
        (dest / "probe.txt").write_text("probe\n")
        _git(dest, "add", "probe.txt", env=self.gitenv)
        _git(dest, "commit", "--quiet", "-m", "probe", env=self.gitenv)
        _git(dest, "push", "--quiet", "-u", "origin", name, env=self.gitenv)
        listing = Path(self.tmp) / f"{name}-pulls.json"
        listing.write_text(pulls)
        gh = self.bin / "gh"
        gh.write_text(
            f"#!{BASH}\nset -euo pipefail\n"
            'query=""; state=all\n'
            "while (($#)); do\n"
            '  case "$1" in --jq) query="$2"; shift ;; --state) state="$2"; shift ;; esac\n'
            "  shift\n"
            "done\n"
            f'"{jq}" -r --arg s "$state" '
            '"map(select(\\$s == \\"all\\" or .state == (\\$s | ascii_upcase))) | ($query) | values"'
            f' < "{listing}"\n'
        )
        gh.chmod(0o755)
        return dest

    def remote_branch_exists(self, name):
        return (
            subprocess.run(
                ["git", "-C", str(self.origin), "show-ref", "--verify", "--quiet", f"refs/heads/{name}"],
                env=self.gitenv,
            ).returncode
            == 0
        )

    def test_done_force_drops_a_worktree_whose_pull_request_closed_unmerged(self):
        dest = self._published_with_pull_requests(
            "closed-probe", '[{"state": "CLOSED", "url": "https://github.com/o/r/pull/7"}]'
        )
        result = self.run_wt("done", "closed-probe", "--repo", str(self.primary), "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dest.exists())
        self.assertFalse(self.branch_exists("closed-probe"))
        self.assertTrue(self.remote_branch_exists("closed-probe"))
        self.assertIn(f"wt: removed {dest} and branch closed-probe\n", result.stdout)
        self.assertNotIn("kept", result.stderr)

    def _pushed_worktree(self, name):
        dest = self._new(name)
        (dest / "parked.txt").write_text("parked work\n")
        _git(dest, "add", "parked.txt", env=self.gitenv)
        _git(dest, "commit", "--quiet", "-m", "parked work", env=self.gitenv)
        _git(dest, "push", "--quiet", "-u", "origin", name, env=self.gitenv)
        gh = self.bin / "gh"
        gh.write_text(f"#!{BASH}\nset -euo pipefail\nexit 1\n")
        gh.chmod(0o755)
        return dest

    def test_done_pushed_drops_a_worktree_whose_head_is_on_origin_and_keeps_the_remote_branch(self):
        dest = self._pushed_worktree("parked-one")
        result = self.run_wt("done", "parked-one", "--repo", str(self.primary), "--pushed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dest.exists())
        self.assertFalse(self.branch_exists("parked-one"))
        self.assertTrue(self.remote_branch_exists("parked-one"))
        self.assertIn("wt: removed", result.stdout)

    def test_done_pushed_keeps_a_worktree_whose_head_is_not_on_origin(self):
        dest = self._pushed_worktree("parked-two")
        (dest / "later.txt").write_text("not pushed\n")
        _git(dest, "add", "later.txt", env=self.gitenv)
        _git(dest, "commit", "--quiet", "-m", "later", env=self.gitenv)
        result = self.run_wt("done", "parked-two", "--repo", str(self.primary), "--pushed")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(
            result.stderr.strip().splitlines()[-1],
            "wt: branch 'parked-two' is not contained in an origin branch — worktree kept",
        )
        self.assertTrue(dest.is_dir())
        self.assertTrue(self.branch_exists("parked-two"))

    def test_done_pushed_keeps_a_worktree_never_pushed(self):
        dest = self._new("parked-three")
        (dest / "unpushed.txt").write_text("unpushed\n")
        _git(dest, "add", "unpushed.txt", env=self.gitenv)
        _git(dest, "commit", "--quiet", "-m", "unpushed", env=self.gitenv)
        result = self.run_wt("done", "parked-three", "--repo", str(self.primary), "--pushed")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not contained in an origin branch", result.stderr)
        self.assertTrue(dest.is_dir())

    def test_done_pushed_refuses_a_dirty_worktree(self):
        dest = self._pushed_worktree("parked-four")
        (dest / "scratch.txt").write_text("uncommitted\n")
        result = self.run_wt("done", "parked-four", "--repo", str(self.primary), "--pushed")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("uncommitted changes", result.stderr)
        self.assertTrue(dest.is_dir())

    def test_done_pushed_refuses_force_so_a_dirty_worktree_is_never_dropped(self):
        dest = self._pushed_worktree("parked-five")
        (dest / "scratch.txt").write_text("uncommitted\n")
        result = self.run_wt("done", "parked-five", "--repo", str(self.primary), "--pushed", "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stderr.strip(), "wt: --pushed and --force do not combine")
        self.assertTrue((dest / "scratch.txt").is_file())

    def test_done_pushed_drops_a_worktree_behind_origin(self):
        dest = self._pushed_worktree("parked-six")
        other = Path(self.tmp) / "other-six"
        _git(Path(self.tmp), "clone", "--quiet", "-b", "parked-six", str(self.origin), str(other), env=self.gitenv)
        (other / "ahead.txt").write_text("ahead\n")
        _git(other, "add", "ahead.txt", env=self.gitenv)
        _git(other, "commit", "--quiet", "-m", "ahead", env=self.gitenv)
        _git(other, "push", "--quiet", "origin", "parked-six", env=self.gitenv)
        result = self.run_wt("done", "parked-six", "--repo", str(self.primary), "--pushed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dest.exists())
        self.assertFalse(self.branch_exists("parked-six"))
        self.assertTrue(self.remote_branch_exists("parked-six"))

    def test_done_pushed_keeps_the_worktree_when_origin_cannot_be_read(self):
        dest = self._pushed_worktree("parked-seven")
        _git(self.primary, "remote", "set-url", "origin", str(Path(self.tmp) / "gone.git"), env=self.gitenv)
        result = self.run_wt("done", "parked-seven", "--repo", str(self.primary), "--pushed")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot read origin branches — worktree kept", result.stderr)
        self.assertTrue(dest.is_dir())

    def test_done_without_force_keeps_a_worktree_whose_pull_request_closed_unmerged(self):
        dest = self._published_with_pull_requests(
            "closed-kept", '[{"state": "CLOSED", "url": "https://github.com/o/r/pull/7"}]'
        )
        result = self.run_wt("done", "closed-kept", "--repo", str(self.primary))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(
            result.stderr,
            "wt: pull request https://github.com/o/r/pull/7 was closed without merging"
            " — pass --force to drop the worktree and branch closed-kept\n",
        )
        self.assertTrue(dest.is_dir())
        self.assertTrue(self.branch_exists("closed-kept"))
        self.assertTrue(self.remote_branch_exists("closed-kept"))

    def test_done_refuses_an_open_or_queued_pull_request_even_with_force(self):
        pulls = {
            "open": '[{"state": "OPEN", "url": "https://github.com/o/r/pull/8"}]',
            "queued-reads-open": '[{"state": "OPEN", "url": "https://github.com/o/r/pull/8"},'
            ' {"state": "CLOSED", "url": "https://github.com/o/r/pull/6"}]',
        }
        for kind, listing in pulls.items():
            name = f"{kind}-pull"
            dest = self._published_with_pull_requests(name, listing)
            for flags in ((), ("--force",)):
                result = self.run_wt("done", name, "--repo", str(self.primary), *flags)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(
                    result.stderr,
                    "wt: pull request https://github.com/o/r/pull/8 is not merged"
                    " — wait for it to land before worktree teardown\n",
                )
                self.assertTrue(dest.is_dir())
                self.assertTrue(self.branch_exists(name))
                self.assertTrue(self.remote_branch_exists(name))

    def test_done_in_a_fork_reads_the_pull_request_merged_on_origin(self) -> None:
        dest = self._new("fork-merged")
        (dest / "fork.txt").write_text("fork\n")
        _git(dest, "add", "fork.txt", env=self.gitenv)
        _git(dest, "commit", "--quiet", "-m", "fork", env=self.gitenv)
        _git(dest, "push", "--quiet", "-u", "origin", "fork-merged", env=self.gitenv)
        fork = "https://github.com/fork-owner/agentihooks.git"
        _git(self.primary, "config", f"url.{self.origin}.insteadOf", fork, env=self.gitenv)
        _git(self.primary, "remote", "set-url", "origin", fork, env=self.gitenv)
        _git(
            self.primary,
            "remote",
            "add",
            "upstream",
            "https://github.com/upstream-owner/agentihooks.git",
            env=self.gitenv,
        )
        calls = Path(self.tmp) / "fork-gh-calls"
        gh = self.bin / "gh"
        gh.write_text(
            f"#!{BASH}\nset -euo pipefail\n"
            f'echo "$*" >> "{calls}"\n'
            'repo=""; state=all\n'
            "while (($#)); do\n"
            '  case "$1" in -R|--repo) repo="$2"; shift ;; --state) state="$2"; shift ;; esac\n'
            "  shift\n"
            "done\n"
            'if [[ "$repo" != github.com/fork-owner/agentihooks ]]; then exit 0; fi\n'
            'if [[ "$state" == merged ]]; then echo 9; else echo MERGED; fi\n'
        )
        gh.chmod(0o755)
        result = self.run_wt("done", "fork-merged", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dest.exists())
        self.assertFalse(self.branch_exists("fork-merged"))
        self.assertFalse(self.remote_branch_exists("fork-merged"))
        self.assertIn("wt: removed", result.stdout)
        self.assertIn("and branch fork-merged", result.stdout)
        self.assertEqual(calls.read_text().count("-R github.com/fork-owner/agentihooks"), 2)

    def test_done_keeps_a_branch_that_gained_commits_after_its_pull_request_merged(self) -> None:
        dest = self._published_with_pull_requests("after-merge", "[]")
        merged = subprocess.run(
            ["git", "-C", str(dest), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        (Path(self.tmp) / "after-merge-pulls.json").write_text(
            f'[{{"state": "MERGED", "url": "https://github.com/o/r/pull/5", "number": 5, "headRefOid": "{merged}"}}]'
        )
        (dest / "late.txt").write_text("late\n")
        _git(dest, "add", "late.txt", env=self.gitenv)
        _git(dest, "commit", "--quiet", "-m", "late", env=self.gitenv)
        late = subprocess.run(
            ["git", "-C", str(dest), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        result = self.run_wt("done", "after-merge", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dest.exists())
        self.assertTrue(self.branch_exists("after-merge"))
        self.assertEqual(
            subprocess.run(
                ["git", "-C", str(self.primary), "rev-parse", "after-merge"], capture_output=True, text=True
            ).stdout.strip(),
            late,
        )
        self.assertIn("kept", result.stderr)
        self.assertNotIn("and branch after-merge", result.stdout)

    def test_done_deletes_a_branch_whose_pull_request_merged_at_its_head(self) -> None:
        dest = self._published_with_pull_requests("at-merge", "[]")
        merged = subprocess.run(
            ["git", "-C", str(dest), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        (Path(self.tmp) / "at-merge-pulls.json").write_text(
            f'[{{"state": "MERGED", "url": "https://github.com/o/r/pull/4", "number": 4, "headRefOid": "{merged}"}}]'
        )
        result = self.run_wt("done", "at-merge", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dest.exists())
        self.assertFalse(self.branch_exists("at-merge"))
        self.assertIn("and branch at-merge", result.stdout)


class DoneOrigin(WtBase):
    def test_done_pushed_drops_heads_contained_in_a_differently_named_origin_branch(self):
        for advanced in (False, True):
            with self.subTest(advanced=advanced):
                name = f"successor-{advanced}"
                remote = f"predecessor-{advanced}"
                dest = Path(self.run_wt("new", name, "--repo", str(self.primary)).stdout.strip())
                (dest / "saved.txt").write_text("saved\n")
                _git(dest, "add", "saved.txt", env=self.gitenv)
                _git(dest, "commit", "--quiet", "-m", "saved", env=self.gitenv)
                head = subprocess.check_output(
                    ["git", "-C", str(dest), "rev-parse", "HEAD"], env=self.gitenv, text=True
                ).strip()
                _git(dest, "push", "--quiet", "origin", f"HEAD:refs/heads/{remote}", env=self.gitenv)
                _git(self.primary, "update-ref", "-d", f"refs/remotes/origin/{remote}", env=self.gitenv)
                if advanced:
                    other = Path(self.tmp) / remote
                    _git(
                        Path(self.tmp), "clone", "--quiet", "-b", remote, str(self.origin), str(other), env=self.gitenv
                    )
                    (other / "later.txt").write_text("later\n")
                    _git(other, "add", "later.txt", env=self.gitenv)
                    _git(other, "commit", "--quiet", "-m", "later", env=self.gitenv)
                    _git(other, "push", "--quiet", "origin", remote, env=self.gitenv)
                result = self.run_wt("done", name, "--repo", str(self.primary), "--pushed")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(dest.exists())
                self.assertFalse(self.branch_exists(name))
                _git(self.origin, "merge-base", "--is-ancestor", head, f"refs/heads/{remote}", env=self.gitenv)


UPSTREAM_GH = """#!{bash}
head=""; fields=""
while (($#)); do
  case "$1" in --head) head="$2"; shift ;; --json) fields="$2"; shift ;; esac
  shift
done
[[ "$head" == "{merged}" ]] || exit 0
case "$fields" in number|number,headRefOid) echo 7 ;; headRefOid) echo {oid} ;; *) echo MERGED ;; esac
"""


class TestDoneLandedByPush(WtBase):
    def _published(self, name: str) -> Path:
        dest = Path(self.run_wt("new", name, "--repo", str(self.primary)).stdout.strip())
        (dest / "work.txt").write_text(f"{name}\n")
        _git(dest, "add", "work.txt", env=self.gitenv)
        _git(dest, "commit", "--quiet", "-m", "work", env=self.gitenv)
        _git(dest, "push", "--quiet", "-u", "origin", name, env=self.gitenv)
        gh = self.bin / "gh"
        gh.write_text(f"#!{BASH}\nexit 0\n")
        gh.chmod(0o755)
        return dest

    def _on_origin(self, branch: str) -> bool:
        listed = subprocess.run(
            ["git", "-C", str(self.origin), "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
            env=self.gitenv,
        )
        return listed.returncode == 0

    def _kept(self, dest: Path, reason: str, *flags: str) -> None:
        result = self.run_wt("done", dest.name, "--repo", str(self.primary), *flags)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(reason, result.stderr)
        self.assertTrue(dest.is_dir())
        self.assertTrue(self.branch_exists(dest.name))
        self.assertTrue(self._on_origin(dest.name))

    @pytest.mark.feature("worktree-done-landed-by-push")
    def test_done_removes_a_worktree_whose_head_was_pushed_to_dev(self) -> None:
        dest = self._published("landed")
        _git(dest, "push", "--quiet", "origin", "HEAD:dev", env=self.gitenv)
        result = self.run_wt("done", "landed", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dest.exists())
        self.assertFalse(self.branch_exists("landed"))
        self.assertFalse(self._on_origin("landed"))

    @pytest.mark.feature("worktree-done-landed-by-push")
    def test_done_keeps_the_remote_branch_that_holds_commits_dev_does_not(self) -> None:
        dest = self._published("rebased")
        _git(dest, "commit", "--quiet", "--amend", "-m", "work, rebased", env=self.gitenv)
        _git(dest, "push", "--quiet", "origin", "HEAD:dev", env=self.gitenv)
        result = self.run_wt("done", "rebased", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dest.exists())
        self.assertTrue(self._on_origin("rebased"))
        self.assertIn("remote branch 'rebased' holds commits that are not on origin/dev", result.stderr)

    @pytest.mark.feature("landed-branch-leaves-github")
    def test_done_hands_the_published_branch_to_the_landed_check(self) -> None:
        for flags in ((), ("--pushed",)):
            with self.subTest(flags=flags):
                dest = self._published(f"handed{len(flags)}")
                _git(dest, "commit", "--quiet", "--amend", "-m", "work, rebased", env=self.gitenv)
                _git(dest, "push", "--quiet", "origin", "HEAD:dev", env=self.gitenv)
                asked = Path(self.tmp) / "asked"
                stub = self.bin / "agentihooks"
                stub.write_text(f'#!{BASH}\n[[ "$1" != gc ]] || echo "$*" > "{asked}"\n')
                stub.chmod(0o755)
                result = self.run_wt("done", dest.name, "--repo", str(self.primary), *flags)
                stub.unlink()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(dest.exists())
                self.assertEqual(asked.read_text(), f"gc --landed {self.primary} --branch {dest.name} --enforce\n")

    @pytest.mark.feature("worktree-done-landed-by-push")
    def test_done_never_deletes_a_protected_branch_the_landed_branch_follows(self) -> None:
        for upstream in ("dev", "main", "master", "v1", "trunk"):
            for merged in (False, True):
                with self.subTest(upstream=upstream, merged=merged):
                    dest = self._published(f"follows-{upstream}-{merged}".lower())
                    _git(dest, "push", "--quiet", "--force", "-u", "origin", f"HEAD:{upstream}", env=self.gitenv)
                    _git(dest, "push", "--quiet", "--force", "origin", "HEAD:dev", env=self.gitenv)
                    if upstream == "trunk":
                        _git(self.origin, "symbolic-ref", "HEAD", "refs/heads/trunk", env=self.gitenv)
                    if merged:
                        oid = subprocess.check_output(["git", "-C", str(dest), "rev-parse", "HEAD"], text=True).strip()
                        (self.bin / "gh").write_text(UPSTREAM_GH.format(bash=BASH, merged=upstream, oid=oid))
                    result = self.run_wt("done", dest.name, "--repo", str(self.primary))
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertFalse(dest.exists())
                    self.assertTrue(self._on_origin(upstream))
                    self.assertIn(f"remote branch '{upstream}' is protected — never deleted", result.stderr)

    @pytest.mark.feature("worktree-done-landed-by-push")
    def test_done_keeps_a_worktree_whose_head_is_only_on_its_own_remote_branch(self) -> None:
        dest = self._published("not-landed")
        self._kept(dest, "is not on origin/dev and has no confirmed merged pull request")
        self._kept(dest, "is not on origin/dev and has no confirmed merged pull request", "--force")

    @pytest.mark.feature("worktree-done-landed-by-push")
    def test_done_keeps_a_dirty_worktree_whose_head_is_on_dev(self) -> None:
        dest = self._published("landed-dirty")
        _git(dest, "push", "--quiet", "origin", "HEAD:dev", env=self.gitenv)
        (dest / "later.txt").write_text("later\n")
        self._kept(dest, "uncommitted changes")
        self._kept(dest, "worktree kept", "--force")

    @pytest.mark.feature("worktree-done-landed-by-push")
    def test_done_keeps_a_landed_worktree_when_dev_cannot_be_fetched(self) -> None:
        dest = self._published("landed-unfetched")
        _git(dest, "push", "--quiet", "origin", "HEAD:dev", env=self.gitenv)
        git = self.bin / "git"
        real = os.readlink(git)
        git.unlink()
        git.write_text(f'#!{BASH}\nfor word in "$@"; do [[ "$word" == fetch ]] && exit 1; done\nexec "{real}" "$@"\n')
        git.chmod(0o755)
        self._kept(dest, "cannot fetch origin/dev")


class TestDoneUpstream(WtBase):
    def _successor(self, name: str, remote: str) -> Path:
        dest = Path(self.run_wt("new", name, "--repo", str(self.primary)).stdout.strip())
        (dest / "continued.txt").write_text("continued\n")
        _git(dest, "add", "continued.txt", env=self.gitenv)
        _git(dest, "commit", "--quiet", "-m", "continued", env=self.gitenv)
        _git(dest, "push", "--quiet", "-u", "origin", f"HEAD:refs/heads/{remote}", env=self.gitenv)
        oid = subprocess.check_output(["git", "-C", str(dest), "rev-parse", "HEAD"], env=self.gitenv, text=True)
        gh = self.bin / "gh"
        gh.write_text(UPSTREAM_GH.format(bash=BASH, merged=remote, oid=oid.strip()))
        gh.chmod(0o755)
        return dest

    def _on_origin(self, branch: str) -> bool:
        listed = subprocess.run(
            ["git", "-C", str(self.origin), "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
            env=self.gitenv,
        )
        return listed.returncode == 0

    @pytest.mark.feature("successor-upstream-branch")
    def test_done_drops_a_successor_whose_upstream_branch_merged(self) -> None:
        dest = self._successor("successor", "predecessor")
        result = self.run_wt("done", "successor", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dest.exists())
        self.assertFalse(self.branch_exists("successor"), result.stderr)
        self.assertFalse(self._on_origin("predecessor"))

    @pytest.mark.feature("successor-upstream-branch")
    def test_done_keeps_a_successor_with_commits_past_its_merged_upstream_head(self) -> None:
        dest = self._successor("ahead", "merged-before")
        (dest / "unpushed.txt").write_text("unpushed\n")
        _git(dest, "add", "unpushed.txt", env=self.gitenv)
        _git(dest, "commit", "--quiet", "-m", "unpushed", env=self.gitenv)
        result = self.run_wt("done", "ahead", "--repo", str(self.primary))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("has commits past the merged pull request", result.stderr)
        self.assertTrue(dest.exists())
        self.assertTrue(self.branch_exists("ahead"))
        self.assertTrue(self._on_origin("merged-before"))

    @pytest.mark.feature("successor-upstream-branch")
    def test_done_pushed_drops_a_successor_whose_merged_upstream_branch_left_origin(self) -> None:
        dest = self._successor("parked", "earlier")
        _git(self.origin, "update-ref", "-d", "refs/heads/earlier", env=self.gitenv)
        result = self.run_wt("done", "parked", "--repo", str(self.primary), "--pushed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dest.exists())
        self.assertFalse(self.branch_exists("parked"))

    @pytest.mark.feature("successor-upstream-branch")
    def test_done_pushed_drops_a_branch_whose_own_merged_head_left_origin(self) -> None:
        dest = self._successor("own", "own")
        _git(self.origin, "update-ref", "-d", "refs/heads/own", env=self.gitenv)
        result = self.run_wt("done", "own", "--repo", str(self.primary), "--pushed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dest.exists())
        self.assertFalse(self.branch_exists("own"))

    @pytest.mark.feature("successor-upstream-branch")
    def test_done_pushed_keeps_a_successor_with_commits_past_its_merged_upstream_head(self) -> None:
        dest = self._successor("later", "merged-earlier")
        _git(self.origin, "update-ref", "-d", "refs/heads/merged-earlier", env=self.gitenv)
        (dest / "unpushed.txt").write_text("unpushed\n")
        _git(dest, "add", "unpushed.txt", env=self.gitenv)
        _git(dest, "commit", "--quiet", "-m", "unpushed", env=self.gitenv)
        result = self.run_wt("done", "later", "--repo", str(self.primary), "--pushed")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not contained in an origin branch", result.stderr)
        self.assertTrue(dest.exists())
        self.assertTrue(self.branch_exists("later"))


CONCURRENT_GIT = """#!{bash}
"{real}" "$@"
rc=$?
if [[ " $* " == *" fetch "* ]]; then
  GIT_EXEC_PATH="{exec_path}" "{real}" -C "{primary}" fetch --quiet origin dev side
fi
exit $rc
"""


class DoneSync(WtBase):
    def _advance(self, clone, branch, name):
        _git(clone, "checkout", "--quiet", "-B", branch, "origin/dev", env=self.gitenv)
        (clone / name).write_text(f"{name}\n")
        _git(clone, "add", name, env=self.gitenv)
        _git(clone, "commit", "--quiet", "-m", name, env=self.gitenv)
        _git(clone, "push", "--quiet", "origin", branch, env=self.gitenv)

    def _arm_concurrent_fetch(self):
        real = shutil.which("git")
        exec_path = subprocess.run([real, "--exec-path"], capture_output=True, text=True, check=True).stdout.strip()
        shim = Path(self.tmp) / "git-exec"
        shim.mkdir()
        for entry in Path(exec_path).iterdir():
            os.symlink(entry, shim / entry.name)
        script = CONCURRENT_GIT.format(bash=BASH, real=real, exec_path=exec_path, primary=self.primary)
        for path in (shim / "git", self.bin / "git"):
            path.unlink(missing_ok=True)
            path.write_text(script)
            path.chmod(0o755)
        self.env["GIT_EXEC_PATH"] = str(shim)

    def test_done_syncs_dev_while_another_session_fetches_two_advanced_branches(self):
        self.run_wt("new", "racing", "--repo", str(self.primary))
        other = Path(self.tmp) / "other"
        _git(Path(self.tmp), "clone", "--quiet", str(self.origin), str(other), env=self.gitenv)
        self._advance(other, "dev", "dev-advance.txt")
        self._advance(other, "side", "side-advance.txt")
        dev_sha = subprocess.run(
            ["git", "-C", str(self.origin), "rev-parse", "dev"], capture_output=True, text=True, env=self.gitenv
        ).stdout.strip()
        self._arm_concurrent_fetch()
        result = self.run_wt("done", "racing", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("local dev synced to origin/dev", result.stdout, result.stderr)
        head = subprocess.run(
            ["git", "-C", str(self.primary), "rev-parse", "HEAD"], capture_output=True, text=True, env=self.gitenv
        ).stdout.strip()
        self.assertEqual(head, dev_sha)


class TestDoneSweptCheckout(WtBase):
    def _head(self, repo: Path, ref: str = "HEAD") -> str:
        return subprocess.check_output(["git", "-C", str(repo), "rev-parse", ref], text=True, env=self.gitenv).strip()

    def _done_with_dev_ahead(self, name: str, command: str) -> tuple[subprocess.CompletedProcess[str], str]:
        dest = Path(self.run_wt("new", name, "--repo", str(self.primary)).stdout.strip())
        other = Path(self.tmp) / f"other-{name}"
        _git(Path(self.tmp), "clone", "--quiet", str(self.origin), str(other), env=self.gitenv)
        _git(other, "commit", "--quiet", "--allow-empty", "-m", name, env=self.gitenv)
        _git(other, "push", "--quiet", "origin", "dev", env=self.gitenv)
        before = self._head(self.primary)
        self.assertNotEqual(before, self._head(self.origin, "dev"))
        stub = self.bin / "agentihooks"
        stub.write_text(f"#!{BASH}\n{command}\n")
        stub.chmod(0o755)
        result = self.run_wt("done", name, "--repo", str(self.primary))
        stub.unlink()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(dest.exists())
        self.assertFalse(self.branch_exists(name))
        return result, before

    @pytest.mark.feature("worktree-done-keeps-installed-checkout")
    def test_done_leaves_a_swept_checkout_where_it_is(self) -> None:
        command = f'[[ "$*" != "deps swept {self.primary}" ]] || echo swept'
        result, before = self._done_with_dev_ahead("landed", command)
        self.assertEqual(self._head(self.primary), before)
        self.assertIn("the next full hour brings origin/dev", result.stdout)
        self.assertNotIn("synced", result.stdout + result.stderr)

    @pytest.mark.feature("worktree-done-keeps-installed-checkout")
    def test_done_syncs_a_checkout_the_command_does_not_call_swept(self) -> None:
        for name, command in (("silent", "exit 0"), ("refused", "exit 1"), ("older", "echo usage; exit 2")):
            with self.subTest(command=command):
                result, _before = self._done_with_dev_ahead(name, command)
                self.assertEqual(self._head(self.primary), self._head(self.origin, "dev"))
                self.assertIn("local dev synced to origin/dev", result.stdout)


class Limits(WtBase):
    def test_new_refuses_below_the_free_space_floor(self):
        self.env["WT_MIN_FREE_GB"] = "999999"
        result = self.run_wt("new", "too-full", "--repo", str(self.primary))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("below the 999999 GB floor", result.stderr)
        self.assertFalse((self.worktree_root / "primary" / "too-full").exists())

    def test_new_and_tmp_refuse_at_the_per_repo_cap(self):
        self.env["WT_MAX_PER_REPO"] = "1"
        self.assertEqual(self.run_wt("new", "first", "--repo", str(self.primary)).returncode, 0)
        for args in (("new", "second"), ("tmp", "third")):
            result = self.run_wt(*args, "--repo", str(self.primary))
            self.assertNotEqual(result.returncode, 0, args)
            self.assertIn("already has 1 worktrees (cap 1", result.stderr)


class TestLinuxDisk(WtBase):
    def _disk_guard(self) -> Path:
        root = Path(self.tmp)
        attempts = root / "windows-attempts"
        shell_env = root / "guard.bash"
        shell_env.write_text(
            "deny_windows() {\n"
            '  local name value current="$1"\n'
            '  case "${current}" in *"/mnt/c"*) printf "%s\\n" "${current}" >> "${WINDOWS_ATTEMPTS}"; exit 91;; esac\n'
            "  while IFS= read -r name; do\n"
            '    value="${!name-}"\n'
            '    case "${value}" in /mnt/c|/mnt/c/*) printf "%s\\n" "${value}" >> "${WINDOWS_ATTEMPTS}"; exit 91;; esac\n'
            "  done < <(compgen -v)\n"
            "}\n"
            "set -T\n"
            "trap 'deny_windows \"$BASH_COMMAND\"' DEBUG\n"
        )
        self.env.update({"BASH_ENV": str(shell_env), "WINDOWS_ATTEMPTS": str(attempts)})
        return attempts

    @pytest.mark.feature("hive-reading-survives-dead-drive")
    def test_new_never_accesses_windows_and_keeps_the_linux_disk_floor(self) -> None:
        root = Path(self.tmp)
        attempts = self._disk_guard()
        probes = root / "disk-probes"
        df = self.bin / "df"
        df.unlink()
        df.write_text(
            f"#!{BASH}\nset -euo pipefail\n"
            'printf \'%s\\n\' "$*" >> "$DISK_PROBES"\n'
            "printf 'Filesystem 1024-blocks Used Available Capacity Mounted\\nlinux 999999999 0 %s 0 /\\n' \"$LINUX_FREE_KB\"\n"
        )
        df.chmod(0o755)
        self.env.update({"DISK_PROBES": str(probes), "WT_MIN_FREE_GB": "50"})
        for name, free, admitted in (("ample", 100, True), ("scarce", 1, False)):
            with self.subTest(free=free):
                self.env["LINUX_FREE_KB"] = str(free * 1048576)
                result = self.run_wt("new", name, "--repo", str(self.primary))
                self.assertFalse(attempts.exists(), attempts.read_text() if attempts.exists() else result.stderr)
                self.assertEqual(result.returncode == 0, admitted, result.stderr)
                if not admitted:
                    self.assertIn("below the 50 GB floor", result.stderr)
                    self.assertFalse((self.worktree_root / "primary" / name).exists())
        self.assertNotIn("/mnt/c", probes.read_text())

    @pytest.mark.feature("hive-reading-survives-dead-drive")
    def test_windows_detector_rejects_literal_and_renamed_variable_probes(self) -> None:
        assert BASH is not None
        attempts = self._disk_guard()
        for index, plant in enumerate(
            (
                "[[ -d /mnt/c/Windows ]] || true",
                'local renamed="/mnt/c"; [[ -d "${renamed}/Windows" ]] || true',
            )
        ):
            with self.subTest(plant=plant):
                before = attempts.read_text() if attempts.exists() else ""
                script = Path(self.tmp) / f"plant-{index}.sh"
                script.write_text(WT.read_text().replace("free_gb() {\n", f"free_gb() {{\n  {plant}\n", 1))
                result = subprocess.run(
                    [BASH, str(script), "new", f"plant-{index}", "--repo", str(self.primary)],
                    cwd=self.primary,
                    env=self.env,
                    capture_output=True,
                    text=True,
                )
                self.assertTrue(attempts.exists(), result.stderr)
                self.assertIn("/mnt/c", attempts.read_text()[len(before) :])


class Eviction(WtBase):
    def setUp(self):
        super().setUp()
        shim = self.bin / "agentihooks"
        shim.write_text(f'#!/bin/sh\nPYTHONPATH="{WT.parents[5]}" exec "{sys.executable}" -m scripts.gc_cli "$@"\n')
        shim.chmod(0o755)
        self.env["WT_MAX_PER_REPO"] = "1"
        self.first = self.worktree_root / "primary" / "first"
        created = self.run_wt("new", "first", "--repo", str(self.primary))
        self.assertEqual(created.returncode, 0, created.stderr)
        _age(self.first, 3600)

    def test_new_evicts_the_oldest_safe_worktree_at_the_cap(self):
        result = self.run_wt("new", "second", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"wt: evicted {self.first}: removed", result.stderr)
        self.assertFalse(self.first.exists())
        self.assertTrue((self.worktree_root / "primary" / "second").is_dir())

    def test_new_refuses_when_no_safe_worktree_is_left(self):
        holder = subprocess.Popen(["sleep", "120"], cwd=self.first)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        result = self.run_wt("new", "second", "--repo", str(self.primary))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "REFUSED — primary already has 1 worktrees (cap 1, WT_MAX_PER_REPO) and no safe worktree is left to evict",
            result.stderr,
        )
        self.assertTrue(self.first.is_dir())
        self.assertFalse((self.worktree_root / "primary" / "second").exists())


class Tmp(WtBase):
    def test_tmp_is_detached_and_done_removes_it_even_when_dirty(self):
        result = self.run_wt("tmp", "plant", "--repo", str(self.primary), "--from", "origin/dev")
        self.assertEqual(result.returncode, 0, result.stderr)
        dest = Path(result.stdout.strip())
        self.assertEqual(dest.parent, self.worktree_root / "primary" / "_tmp")
        self.assertTrue(dest.name.startswith("plant-"))
        self.assertEqual(self.branch_of(dest), "HEAD")
        (dest / "planted.txt").write_text("fault\n")
        removed = self.run_wt("done", str(dest))
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertFalse(dest.exists())
        self.assertFalse((self.worktree_root / "primary" / "_tmp").exists())

    def test_tmp_rejects_an_unknown_ref(self):
        result = self.run_wt("tmp", "bad", "--repo", str(self.primary), "--from", "no-such-ref")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list((self.worktree_root / "primary" / "_tmp").iterdir()), [])


class BaseBranch(WtBase):
    def setUp(self):
        super().setUp()
        _git(self.primary, "checkout", "--quiet", "-b", "trunk", env=self.gitenv)
        (self.primary / "trunk.txt").write_text("trunk only\n")
        _git(self.primary, "add", "trunk.txt", env=self.gitenv)
        _git(self.primary, "commit", "--quiet", "-m", "trunk", env=self.gitenv)
        _git(self.primary, "push", "--quiet", "origin", "trunk", env=self.gitenv)
        self.env["WT_BASE_BRANCH"] = "trunk"

    def test_new_cuts_from_the_configured_base_branch(self):
        result = self.run_wt("new", "on-trunk", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((Path(result.stdout.strip()) / "trunk.txt").is_file())

    def test_the_base_branch_is_a_protected_name(self):
        result = self.run_wt("new", "trunk", "--repo", str(self.primary))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("protected branch name", result.stderr)

    def test_ls_and_done_follow_the_base_branch(self):
        self.run_wt("new", "follow", "--repo", str(self.primary))
        listed = self.run_wt("ls", "--repo", str(self.primary))
        self.assertIn("vs origin/trunk", listed.stdout)
        done = self.run_wt("done", "follow", "--repo", str(self.primary))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("local trunk synced to origin/trunk", done.stdout)
        self.assertIn("and branch follow", done.stdout)

    def test_tmp_defaults_to_the_base_branch(self):
        result = self.run_wt("tmp", "probe", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((Path(result.stdout.strip()) / "trunk.txt").is_file())


class TestLabRemote(WtBase):
    LAB = "http://lab.invalid/origin.git"

    def remotes(self, path: Path) -> str:
        return subprocess.run(
            ["git", "-C", str(path), "remote", "-v"], capture_output=True, text=True, env=self.gitenv, check=True
        ).stdout

    def config(self, key: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.primary), "config", "--get", key], capture_output=True, text=True, env=self.gitenv
        ).stdout.strip()

    @pytest.mark.feature("lab-remote-in-workspaces")
    def test_new_and_tmp_give_the_repository_the_lab_remote_and_its_token_helper(self) -> None:
        from scripts.ci_lab.remote import checkout

        self.env["AGENTIHOOKS_LAB_REMOTE"] = self.LAB
        for args in (("new", "feature-x"), ("tmp", "probe")):
            with self.subTest(command=args[0]):
                if self.config("remote.lab.url"):
                    _git(self.primary, "remote", "remove", "lab", env=self.gitenv)
                result = self.run_wt(*args, "--repo", str(self.primary))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"lab\t{self.LAB} (push)", self.remotes(Path(result.stdout.strip())))
                self.assertEqual(self.config(f"credential.{self.LAB}.helper"), checkout.HELPER)

    @pytest.mark.feature("lab-remote-in-workspaces")
    def test_new_points_an_existing_lab_remote_at_the_lab_url(self) -> None:
        _git(self.primary, "remote", "add", "lab", "http://old.invalid/origin.git", env=self.gitenv)
        self.env["AGENTIHOOKS_LAB_REMOTE"] = self.LAB
        result = self.run_wt("new", "feature-x", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.config("remote.lab.url"), self.LAB)

    @pytest.mark.feature("lab-remote-in-workspaces")
    def test_new_adds_no_lab_remote_when_unset_or_for_another_repository(self) -> None:
        for lab in ("", "http://lab.invalid/agentihooks.git"):
            with self.subTest(lab=lab):
                self.env["AGENTIHOOKS_LAB_REMOTE"] = lab
                result = self.run_wt("new", f"feature-{len(lab)}", "--repo", str(self.primary))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("lab\t", self.remotes(Path(result.stdout.strip())))

    def own(self, origin: str) -> None:
        _git(self.primary, "config", f"url.{self.origin}.insteadOf", origin, env=self.gitenv)
        _git(self.primary, "remote", "set-url", "origin", origin, env=self.gitenv)

    @pytest.mark.feature("wt-lab-remote-owner")
    def test_new_adds_no_lab_remote_for_the_same_repository_under_another_owner(self) -> None:
        labs = (
            "http://lab.invalid/other-owner/origin.git",
            "ssh://git@lab.invalid/other-owner/origin.git",
            "git@lab.invalid:other-owner/origin.git",
        )
        for origin in (
            "https://github.com/The-Cloud-Clockwork/origin.git",
            "git@github.com:the-cloud-clockwork/origin",
        ):
            self.own(origin)
            for lab in labs:
                with self.subTest(origin=origin, lab=lab):
                    self.env["AGENTIHOOKS_LAB_REMOTE"] = lab
                    result = self.run_wt("new", f"feature-{len(origin)}-{labs.index(lab)}", "--repo", str(self.primary))
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertNotIn("lab\t", self.remotes(Path(result.stdout.strip())))
                    self.assertEqual(self.config(f"credential.{lab}.helper"), "")

    @pytest.mark.feature("wt-lab-remote-owner")
    def test_new_gives_the_lab_remote_to_the_same_owner_and_to_an_ownerless_mirror(self) -> None:
        from scripts.ci_lab.remote import checkout

        self.own("git@github.com:The-Cloud-Clockwork/origin.git")
        labs = (
            "http://lab.invalid/the-cloud-clockwork/origin.git",
            "git@lab.invalid:THE-CLOUD-CLOCKWORK/origin.git",
            "SSH://git@lab.invalid/The-Cloud-Clockwork/origin.git",
            "https://lab.invalid/group//The-Cloud-Clockwork///origin.git/",
            "/mirror/other-owner/origin.git",
            "file:///mirror/other-owner/origin.git",
            f"{self.LAB}/",
            self.LAB,
        )
        for lab in labs:
            with self.subTest(lab=lab):
                self.env["AGENTIHOOKS_LAB_REMOTE"] = lab
                result = self.run_wt("new", f"feature-{labs.index(lab)}", "--repo", str(self.primary))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"lab\t{lab} (push)", self.remotes(Path(result.stdout.strip())))
                self.assertEqual(self.config(f"credential.{lab}.helper"), checkout.HELPER)

    @pytest.mark.feature("wt-lab-remote-owner")
    def test_new_and_tmp_add_no_lab_remote_for_an_ownerless_or_different_origin_owner(self) -> None:
        lab = "https://lab.invalid/the-cloud-clockwork/origin.git"
        self.env["AGENTIHOOKS_LAB_REMOTE"] = lab
        for index, origin in enumerate((str(self.origin), "https://github.com/another-owner/origin.git")):
            if index:
                self.own(origin)
            for command in ("new", "tmp"):
                with self.subTest(origin=origin, command=command):
                    result = self.run_wt(command, f"owner-mismatch-{index}-{command}", "--repo", str(self.primary))
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertNotIn("lab\t", self.remotes(Path(result.stdout.strip())))
                    self.assertEqual(self.config(f"credential.{lab}.helper"), "")


class FromRef(WtBase):
    def setUp(self):
        super().setUp()
        other = Path(self.tmp) / "other"
        _git(Path(self.tmp), "clone", "--quiet", str(self.origin), str(other), env=self.gitenv)
        _git(other, "checkout", "--quiet", "-b", "dep", env=self.gitenv)
        (other / "dep.txt").write_text("dependency work\n")
        _git(other, "add", "dep.txt", env=self.gitenv)
        _git(other, "commit", "--quiet", "-m", "dep", env=self.gitenv)
        _git(other, "push", "--quiet", "origin", "dep", env=self.gitenv)
        self.dep_sha = self.rev(other, "HEAD")
        self.dev_sha = self.rev(self.origin, "dev")

    def rev(self, repo, ref):
        return subprocess.run(
            ["git", "-C", str(repo), "rev-parse", ref], capture_output=True, text=True, env=self.gitenv
        ).stdout.strip()

    def test_new_from_a_ref_starts_at_that_ref(self):
        result = self.run_wt("new", "stacked", "--repo", str(self.primary), "--from", "origin/dep")
        self.assertEqual(result.returncode, 0, result.stderr)
        dest = Path(result.stdout.strip())
        self.assertEqual(dest, self.worktree_root / "primary" / "stacked")
        self.assertEqual(self.branch_of(dest), "stacked")
        self.assertEqual(self.rev(dest, "HEAD"), self.dep_sha)
        self.assertTrue((dest / "dep.txt").is_file())

    def test_new_without_from_starts_at_origin_dev(self):
        result = self.run_wt("new", "plain", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        dest = Path(result.stdout.strip())
        self.assertEqual(self.rev(dest, "HEAD"), self.dev_sha)
        self.assertFalse((dest / "dep.txt").exists())

    def test_new_refuses_an_unknown_ref_and_leaves_nothing(self):
        result = self.run_wt("new", "orphan", "--repo", str(self.primary), "--from", "origin/no-such-branch")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.worktree_root / "primary" / "orphan").exists())
        self.assertFalse(self.branch_exists("orphan"))

    def test_new_from_a_ref_still_refuses_protected_names(self):
        result = self.run_wt("new", "dev", "--repo", str(self.primary), "--from", "origin/dep")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("protected branch name", result.stderr)

    def test_done_still_judges_merged_against_origin_dev(self):
        self.run_wt("new", "stacked-done", "--repo", str(self.primary), "--from", "origin/dep")
        result = self.run_wt("done", "stacked-done", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.branch_exists("stacked-done"))
        self.assertIn("commits not on origin/dev", result.stderr)


class Lease(WtBase):
    def test_new_and_tmp_record_the_owner_through_agentihooks(self):
        log = Path(self.tmp) / "lease.log"
        fake = self.bin / "agentihooks"
        fake.write_text(f'#!{BASH}\necho "$@" >> {log}\n')
        fake.chmod(0o755)
        new = self.run_wt("new", "owned", "--repo", str(self.primary)).stdout.strip()
        tmp = self.run_wt("tmp", "probe", "--repo", str(self.primary)).stdout.strip()
        leases = [line for line in log.read_text().splitlines() if line.startswith("lease ")]
        self.assertEqual(leases, [f"lease {new} --kind worktree", f"lease {tmp} --kind ephemeral"])

    def test_done_releases_the_worktree_serena_backend_before_removing_it(self):
        log = Path(self.tmp) / "lease.log"
        fake = self.bin / "agentihooks"
        fake.write_text(f'#!{BASH}\necho "$@" >> {log}\n')
        fake.chmod(0o755)
        new = self.run_wt("new", "released", "--repo", str(self.primary)).stdout.strip()
        self.run_wt("done", "released", "--repo", str(self.primary))
        self.assertIn(f"serena release {new}", log.read_text().splitlines())


NAMER = """#!{bash}
[[ "$1" == name ]] || exit 0
base=engineer-a1b2c3-0002
if [[ -n "${{NO_SESSION:-}}" ]]; then echo "name: no session" >&2; exit 3; fi
if [[ "$2" == tmp ]]; then built="$base-tmp-1"; else built="$base"; fi
check=""
while [[ $# -gt 0 ]]; do [[ "$1" == --check ]] && check="$2"; shift; done
if [[ -z "$check" ]]; then echo "$built"; exit 0; fi
[[ "$check" == "$base" || "$check" == "$base"-* ]] && exit 0
echo "name: names come from code; use $built" >&2
exit 1
"""


class Names(WtBase):
    def setUp(self):
        super().setUp()
        fake = self.bin / "agentihooks"
        fake.write_text(NAMER.format(bash=BASH))
        fake.chmod(0o755)

    def test_new_without_a_name_takes_the_built_name(self):
        result = self.run_wt("new", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        dest = Path(result.stdout.strip())
        self.assertEqual(dest, self.worktree_root / "primary" / "engineer-a1b2c3-0002")
        self.assertEqual(self.branch_of(dest), "engineer-a1b2c3-0002")

    def test_new_refuses_a_name_the_session_did_not_build(self):
        result = self.run_wt("new", "my-feature", "--repo", str(self.primary))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("names come from code", result.stderr)
        self.assertFalse((self.worktree_root / "primary" / "my-feature").exists())

    def test_tmp_without_a_name_takes_the_built_name_exactly(self):
        result = self.run_wt("tmp", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            Path(result.stdout.strip()), self.worktree_root / "primary" / "_tmp" / "engineer-a1b2c3-0002-tmp-1"
        )

    def test_a_given_name_stands_outside_an_agent_session(self):
        self.env["NO_SESSION"] = "1"
        result = self.run_wt("new", "operator-fix", "--repo", str(self.primary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(result.stdout.strip()).name, "operator-fix")


if __name__ == "__main__":
    unittest.main()
