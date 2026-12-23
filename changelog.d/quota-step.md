### Fixed

- The claim order's banded, guarded and deferred sets are computed once per ledger document instead of up to six times, so `claim_key` and the dispatch queue it builds no longer walk the same document's dependency graph repeatedly on every tick pass; the task order they return is unchanged.
