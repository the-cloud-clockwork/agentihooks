## What will be built

Replace the stale "Only a master changes conditions." sentence in
`profiles/package/doctrine.yaml`'s `rule.toolbelt.use-agentihooks` digest
(level `always`, so every agent's instructions carry it) with the current
block-list rule, in the same or fewer words, as the operator fixed the
code on 30 December but this digest still states the old allow-list rule.

## Code areas touched

- `profiles/package/doctrine.yaml` line 169 only: the digest sentence.
- No other package place carries the same claim (searched `profiles/package`
  for `only a master` near `condition`, and `condition_set`/`condition_clear`
  mentions in `doctrine.yaml`, enforcement JSON and `scripts/` prompt text —
  the only other hit is `hooks/context/conditions.py`'s `QUICK_MASTER_ONLY`,
  which is correct and untouched: a quick swarm's non-master seat really is
  still refused).
- The linked bundle (`agentihooks-bundle`, branch `dev`) carries no copy of
  this text at all: no `agentihooks-toolbelt.md`, no `doctrine.yaml` digest
  naming "toolbelt" or "conditions" in any of its profiles. Nothing to
  report changed there; reporting its absence as asked.

## What might break

- The digest budget is 400 characters (`tests/doctrine/test_budget.py`'s
  `LIMITS["digest"]`); the new sentence must keep the whole digest under it
  (trivial margin: the old sentence is already short).
- `tests/test_package_doctrine.py` only bounds digest length (0–400), not
  its wording, so no snapshot test needs updating for the text itself.
- Nothing else in the package or the bundle repeats this claim, so no
  second place needs the same fix this round.

## Regression tests

No new test: this is a wording-accuracy fix to doctrine content with no
behavioural change, nothing to regress. Run, red-impossible-but-verify,
in CI only, the tests that name the condition tools, the toolbelt rule or
the doctrine/digest machinery, so a second round does not come back red:
`gh workflow run proofs.yml --ref BRANCH -f proof=tests -f tests="tests/
doctrine/test_budget.py tests/test_package_doctrine.py tests/doctrine/
test_compile.py tests/doctrine/test_loader.py tests/doctrine/test_gate.py
tests/doctrine/test_doctrine_search.py tests/doctrine/test_document_coverage.py
tests/test_doctrine_write_guard.py tests/test_cli_doctrine.py
tests/test_mcp_doctrine.py tests/test_doctrine_triggers.py
tests/profiles/test_doctrine_check.py tests/profiles/test_doctrine_sidecar.py
tests/profiles/test_doctrine_size.py tests/test_toolbelt_rule_budget.py
tests/feature_checks/test_doctrine_winning_layer.py"`. No Python changed,
so no `-f proof=type-gate` run this time.

## Resources needed

None: one YAML line, same worktree, GitHub Actions `proofs.yml` only.

## Protection plan

- Read the diff once against the operator's words before pushing.
- Rebase on `origin/dev` right before pushing; push straight to `dev`, no PR.
- Do not sync the primary `dev` checkout when the worktree closes (operator
  allows new code on this computer only on the full hour; the hive restarts
  on every move) — use `wt.sh done --no-sync` if offered, else remove the
  worktree without pulling into the primary checkout.
- Report the landed commit the moment it is green, and the bundle search
  result, without waiting on the full `dev` round.
