from typing import Any


class UnknownCounted:
    def live_names(self, records: dict[str, Any]) -> set[str]:
        return {
            name
            for name, record in records.items()
            # ruleid: feature-hive-codex-positive-census
            if live_binding.server_alive(record) is not False
        }


class PositiveOnly:
    def live_names(self, records: dict[str, Any]) -> set[str]:
        return {
            name
            for name, record in records.items()
            # ok: feature-hive-codex-positive-census
            if live_binding.server_alive(record) is True
        }


class EmptySkipped:
    def gone(self, names: object, name: str, observed: int, launched: int) -> bool:
        # ruleid: feature-hive-empty-census-gone
        return isinstance(names, list) and names and name not in names and observed - launched >= 120000


class EmptyObserved:
    def gone(self, names: object, name: str, observed: int, launched: int) -> bool:
        # ok: feature-hive-empty-census-gone
        return isinstance(names, list) and name not in names and observed - launched >= 120000


class OthersRequired:
    # ruleid: feature-hive-empty-census-vanished
    def unlisted(self, report: dict[str, Any], name: str, launched: int) -> bool:
        names = report.get("names")
        return isinstance(names, list) and name not in names and (bool(names) or report.get("started_at", 0) > launched)


class EmptyAllowed:
    # ok: feature-hive-empty-census-vanished
    def unlisted(self, report: dict[str, Any], name: str, launched: int) -> bool:
        names = report.get("names")
        return (
            isinstance(names, list)
            and name not in names
            and (
                bool(names)
                or report.get("started_at", 0) > launched
                or report.get("observed_at", 0) - launched >= 120000
            )
        )
