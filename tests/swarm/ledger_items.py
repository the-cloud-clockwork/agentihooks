from typing import Any


class LedgerItems:
    def item(self, slug, path):
        name, _, item_id = path.partition("/")
        return next((entry for entry in self.state(slug).get(name) or [] if entry.get("id") == item_id), None)

    def parts(self: Any, slug: str, *keys: str) -> dict[str, Any]:
        state, found = self.state(slug), dict[str, Any]()
        for name, _, item_id in (key.partition("/") for key in keys):
            if name in state:
                rows = state[name]
                found[name] = [row for row in rows if row.get("id") == item_id] if item_id else rows
        return found

    def listed(self: Any, slug: str, collection: str, names: tuple[str, ...]) -> list[dict[str, Any]]:
        rows = self.state(slug).get(collection) or []
        return [{name: row[name] for name in names if name in row} for row in rows]

    def watchdog_copy(self, slug):
        return {}
