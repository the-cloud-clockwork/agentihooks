class WeekRenamed:
    def format_selection(self, account: str, week: str) -> str:
        # ruleid: feature-evaluation-reads-launch-line-and-restart-notice
        parts = [
            f"account={account}",
            f"week_left={week}",
        ]
        return "[agenti] " + " ".join(parts)


class AccountAfterTheWeek:
    def format_selection(self, account: str, week: str) -> str:
        # ruleid: feature-evaluation-reads-launch-line-and-restart-notice
        parts = [f"7d_left={week}", f"name={account}"]
        return "[agenti] " + " ".join(parts)


class LineKept:
    def format_selection(self, account: str, routing: str, week: str) -> str:
        # ok: feature-evaluation-reads-launch-line-and-restart-notice
        parts = [
            f"account={account}",
            f"routing_left={routing}",
            f"7d_left={week}",
        ]
        return "[agenti] " + " ".join(parts)


class WeekRenamedWithTypes:
    def format_selection(self, account: str, week: str) -> str:
        # ruleid: feature-evaluation-reads-launch-line-and-restart-notice
        parts: list[str] = [f"account={account}", f"week_left={week}"]
        return "[agenti] " + " ".join(parts)


class LineKeptWithTypes:
    def format_selection(self, account: str, week: str) -> str:
        # ok: feature-evaluation-reads-launch-line-and-restart-notice
        parts: list[str] = [f"account={account}", f"7d_left={week}"]
        return "[agenti] " + " ".join(parts)


class NoticeRewordedWithType:
    # ruleid: feature-evaluation-reads-launch-line-and-restart-notice
    RESTARTING: str = "The server is busy with an update. Try again shortly."


class NoticeKeptInOtherPieces:
    # ok: feature-evaluation-reads-launch-line-and-restart-notice
    RESTARTING = (
        "This call did not run: the code of the agentihooks server "
        "changed on disk, so the server "
        "restarts now. Call again in a moment."
    )


class NoticeReworded:
    # ruleid: feature-evaluation-reads-launch-line-and-restart-notice
    RESTARTING = "The server is busy with an update. Try again shortly."


class NoticeKept:
    # ok: feature-evaluation-reads-launch-line-and-restart-notice
    RESTARTING = (
        "This call did not run: the code of the agentihooks server changed on disk, so the server restarts now. "
        "Call again in a moment."
    )


class BareLineReworded:
    def fallback_line(self, reason: object) -> str:
        # ruleid: feature-evaluation-reads-launch-line-and-restart-notice
        return f"[agenti] no account for this launch, starting the plain login: {reason}"


class BareLineWithoutItsReason:
    def fallback_line(self, reason: object) -> str:
        # ruleid: feature-evaluation-reads-launch-line-and-restart-notice
        return "[agenti] router unavailable; launching bare Claude"


class BareLineKept:
    def fallback_line(self, reason: object) -> str:
        # ok: feature-evaluation-reads-launch-line-and-restart-notice
        return f"[agenti] router unavailable ({reason}); launching bare Claude"
