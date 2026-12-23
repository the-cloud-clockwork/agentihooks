### Fixed

- `master_logins.fable_usage` gives its `found` list an explicit tuple type and casts what it reads from `quota_usage.latest_snapshot`'s window dict, so `scripts/master_logins.py` holds its strict type gate baseline again.
- `storage.ledger_life_probe` returns `list[dict[str, Any]]` instead of a bare `dict`.
