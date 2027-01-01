import fcntl
import json
import os
import time
from pathlib import Path
from typing import Any, Protocol

from hooks.secrets import redact
from scripts.swarm.health.findings import Finding

HOUR = 3600
DAY = 86400
ADDRESS_DELAY = 300
ATTEMPTS = 3


class Backend(Protocol):
    def machines(self) -> list[str]: ...
    def observe(self, machine: str, /) -> list[dict[str, Any]]: ...
    def act(self, machine: str, row: dict[str, Any], action: str, /) -> None: ...
    def notify(self, slug: str, reason: str) -> None: ...
    def current_targets(self, machine: str, /) -> dict[str, str] | None: ...
    def refresh(self, targets: dict[str, str]) -> None: ...
    def slugs(self) -> list[str]: ...


class Watch:
    def __init__(self, root: Path, backend: Backend) -> None:
        self.root, self.backend = root, backend
        self.state: dict[str, Any] = {}

    def _save(self) -> None:
        staged = self.root / "state.tmp"
        with os.fdopen(os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as handle:
            json.dump(self.state, handle)
            handle.flush()
            os.fsync(handle.fileno())
        staged.replace(self.root / "state.json")

    def _event(
        self, machine: str, row: dict[str, Any], at: float, kind: str, reason: str, action: str, outcome: str
    ) -> None:
        record = {
            "at": at,
            "machine": machine,
            "agent": row.get("agent", ""),
            "slug": row.get("slug", ""),
            "execution": row.get("execution", ""),
            "pane": row.get("pane", ""),
            "terminal": row.get("terminal", ""),
            "kind": kind,
            "reason": redact(reason, mode="strict")[:2000],
            "action": action,
            "outcome": outcome,
            "last_lines": redact("\n".join(str(row.get("last_lines", "")).splitlines()[-40:]), mode="strict")[-8000:],
        }
        with os.fdopen(
            os.open(self.root / "incidents.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a"
        ) as handle:
            handle.write(json.dumps(record) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _notice(self, key: str, slug: str, reason: str) -> None:
        notices = self.state.setdefault("notices", {})
        if key in notices:
            return
        self.backend.notify(slug, reason)
        notices[key] = True
        self._save()

    def _untold(self, machine: str, row: dict[str, Any], at: float, error: Exception) -> None:
        reason = f"the master was not told; {type(error).__name__}: {error}"
        self._event(machine, row, at, "dead-pane-notice", reason, "tell the master", "failed")

    def _tell(self, machine: str, row: dict[str, Any], at: float, key: str, reason: str) -> None:
        try:
            self._notice(key, row["slug"], reason)
        except Exception as error:
            self._untold(machine, row, at, error)

    def _pane(self, machine: str, row: dict[str, Any], at: float) -> None:
        if row.get("present") and row.get("pane") and not row.get("owned"):
            self._event(
                machine, row, at, "dead-pane-unknown", "pane ownership is unknown", "leave unchanged", "unknown"
            )
            return
        if not all(row.get(key) for key in ("owned", "present", "terminal", "slug", "agent", "execution")):
            return
        alive, viewer = row.get("agent_alive"), row.get("viewer_alive")
        if alive is None or viewer is None or (alive is True and viewer is True):
            return
        key = f"{row['slug']}/{row['execution']}"
        action, kind, reason = "close", "dead-pane-ended", str(row.get("reason") or "agent process ended")
        if alive is True:
            action, kind, reason = "reopen", "dead-pane-viewer", "viewer missing while agent process is alive"
            attempts = self.state.setdefault("attempts", {})
            recent = [stamp for stamp in attempts.get(key, []) if at - HOUR < stamp <= at]
            attempts[key] = recent
            if len(recent) >= ATTEMPTS:
                self._event(machine, row, at, kind, reason, "retry limit", "suppressed")
                self._tell(
                    machine,
                    row,
                    at,
                    key,
                    f"The viewer of {row['agent']} on {machine} failed three repairs in one hour; its evidence is kept.",
                )
                return
            attempts[key].append(at)
            self.state.setdefault("notices", {}).pop(key, None)
            self._save()
        self._event(machine, row, at, kind, reason, action, "pending")
        try:
            if action == "close":
                evidence = redact("\n".join(str(row.get("last_lines", "")).splitlines()[-40:]), mode="strict")[-2000:]
                message = redact(
                    f"{row['agent']} on {machine}: {reason}. Original pane output:\n{evidence}", mode="strict"
                )
                self._notice(f"close/{machine}/{key}/{row['pane']}/{row['terminal']}", row["slug"], message)
            self.backend.act(machine, row, action)
        except Exception as error:
            self._event(machine, row, at, kind, f"{reason}; {type(error).__name__}: {error}", action, "failed")
        else:
            self._event(machine, row, at, kind, reason, action, "success")

    def _unreachable(self, machine: str, at: float, error: Exception) -> None:
        reason = f"machine could not be inspected: {type(error).__name__}: {error}"
        self._event(machine, {}, at, "dead-pane-machine", reason, "leave unchanged", "unreachable")
        outages = self.state.setdefault("outages", {})
        since = outages.setdefault(machine, at)
        self._save()
        if at - since < ADDRESS_DELAY:
            return
        try:
            targets = self.backend.current_targets(machine)
        except Exception as failed:
            self._event(
                machine,
                {},
                at,
                "dead-pane-address",
                f"address discovery failed: {type(failed).__name__}",
                "leave unchanged",
                "unreachable",
            )
            targets = None
        if targets:
            self._event(
                machine,
                {},
                at,
                "dead-pane-address",
                "live hive has current pod targets",
                "refresh machine entries",
                "pending",
            )
            try:
                self.backend.refresh(targets)
            except Exception as failed:
                self._event(machine, {}, at, "dead-pane-address", str(failed), "refresh machine entries", "failed")
                return
            self._event(
                machine,
                {},
                at,
                "dead-pane-address",
                "live hive has current pod targets",
                "refresh machine entries",
                "success",
            )
            outages[machine] = at
            self._save()
        else:
            try:
                slugs = self.backend.slugs()
            except Exception as error:
                self._untold(machine, {}, at, error)
                return
            for slug in slugs:
                self._tell(
                    machine,
                    {"slug": slug},
                    at,
                    f"address/{machine}/{slug}",
                    f"The machine {machine} has not answered for five minutes and has no verified current hive address; its panes were left unchanged.",
                )

    def run_pass(self, at: float | None = None) -> None:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with os.fdopen(os.open(self.root / "lock", os.O_CREAT | os.O_RDWR, 0o600), "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            path = self.root / "state.json"
            self.state = json.loads(path.read_text()) if path.exists() else {}
            now = time.time() if at is None else at
            for machine in self.backend.machines():
                try:
                    rows = self.backend.observe(machine)
                except Exception as error:
                    self._unreachable(machine, now, error)
                    continue
                self.state.setdefault("outages", {}).pop(machine, None)
                for row in rows:
                    self._pane(machine, row, now)
            self._save()

    def last_day(self, at: float | None = None) -> list[dict[str, Any]]:
        now = time.time() if at is None else at
        path = self.root / "incidents.jsonl"
        if not path.exists():
            return []
        rows: list[dict[str, Any]] = []
        with path.open() as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                    if now - DAY <= float(row["at"]) <= now:
                        rows.append(row)
                except (ValueError, KeyError, TypeError):
                    continue
        return rows

    def findings(self, at: float | None = None) -> list[Finding]:
        rows = [row for row in self.last_day(at) if row["outcome"] != "pending"]
        kinds: dict[str, dict[str, dict[str, Any]]] = {}
        for row in rows:
            key = f"{row['machine']}/{row['agent']}"
            kinds.setdefault(row["kind"], {})[key] = row
        return [
            Finding(
                kind,
                "operator",
                f"{len(found)} affected panes or machines",
                tuple(found),
                "one incident",
                measure=len(found),
                rows=tuple(found.values()),
                rows_total=len(found),
                last_outcome="observed",
            )
            for kind, found in sorted(kinds.items())
        ]
