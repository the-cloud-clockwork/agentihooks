---
title: Feature map
parent: Reference
nav_order: 63
---

# Feature map

`feature-map.json` at the repository root gives every user visible behaviour of
the swarm a stable id, the seam its tests observe, the suite tests that cover it
and, where one exists, a live check the Doctor runs against the running swarms.
Its `features` list supports legacy maps. With `"fragments": true`, the loader also
discovers one entry per file under `feature-map.d/`. The filename is the SHA256
of the feature id followed by `.json`; `scripts.feature_map.entry_path` computes
it. New or changed behaviours edit only their own record, leaving unrelated
entries and the root metadata untouched. The root keeps retired records and
the unmapped rule list. Duplicate ids and mismatched filenames fail validation.

This repository sets `"fragments": true`, so a new feature gets its own record.
Run the record path command from the repository root to get its path:

```bash
python -m scripts.feature_map --record FEATURE_ID
```

It prints the path relative to the working folder, `feature-map.d/` followed by
the SHA256 of the id and `.json`, and writes nothing. It prints a path for any
id without reading the map, so first check that the root `features` list has
no entry for the id: an entry that already sits there stays there and is
edited in place. The [tick step scaffold](tick-step-scaffold.md) writes a new
tick feature's record itself. For any other new feature, write the entry
object alone, without a `features` list around it, to a new file at that
path, and leave `feature-map.json` unchanged.

## Preserve untouched entries

The tick scaffold inserts a missing feature or adds its test node to the selected
feature's `tests` list. For inline entries it replaces only that entry's JSON,
keeping every surrounding byte, including unrelated entries, unchanged. With
fragments enabled, it writes only the selected feature's record when the root
map has no inline entry for that id.

For example, scaffold a step using a new feature id to insert its record:

```bash
python -m scripts.tick.new_step "probe widgets" --group widgets --lane tick \
  --interval 120 --effects ledger,inbox --feature tick-step-widgets --module widgets
```

Using an existing feature id instead adds the new test node to that entry.
The other scaffold artefacts still change as described in
[Tick step scaffold](tick-step-scaffold.md). Avoid serializing the whole feature
map to add or update one entry.

The base comparison gate rejects an entry whose decoded JSON value is unchanged
but whose serialized JSON text differs. This covers inline entries and fragment
records, including indentation, object key order, Unicode escaping and line
endings inside an entry. New entries and real content changes remain allowed.

Run the gate with `BASE_TREE` set to the base checkout directory containing
`feature-map.json` and its fragment records:

```bash
python -m scripts.feature_map --root . --base "$BASE_TREE"
```

A clean addition passes. Reformatting an unchanged entry fails with
`feature map serialization churn in unchanged entries` followed by its id.
Restore that entry's original serialization and rerun. The pull request gate
supplies the base checkout; omitting `--base` checks links and metadata without
comparing serialization.

## Origins

Every entry names where it came from in `origin`:

| Origin | Meaning | Extra keys it requires |
| --- | --- | --- |
| `operator` | A feature the operator ordered in his own words | `operator_words`, `ordered_at`, `ledger_item`, `semgrep_rule`, `live_check` |
| `regression` | A behaviour pinned after an incident | `ledger_item` of the incident task |
| `inventory` | An existing behaviour recorded with the tests that already cover it | none |

## Keys

| Key | Required | Value |
| --- | --- | --- |
| `id` | Every entry | Unique feature name, used by the test marker and the Doctor finding |
| `origin` | Every entry | `operator`, `regression` or `inventory` |
| `behaviour` | Every entry | One plain sentence describing the behaviour |
| `seam` | Every entry | The public boundary the tests observe |
| `tests` | Every entry, unless `behaviour_test` is given | List of suite node ids, for example `tests/test_login.py::test_shared` |
| `behaviour_test` | Optional | One suite node id, accepted in place of or beside `tests` |
| `operator_words` | `operator` | Verbatim operator quotation, including voice typing |
| `ordered_at` | `operator` | Order date as `YYYY-MM-DD` |
| `ledger_item` | `operator`, `regression`; optional for `inventory` | Source as `ledger:SLUG/tasks/ITEM`, or a `phases`, `comments` or `chat` item |
| `semgrep_rule` | `operator`; optional otherwise | Rule id from `.semgrep/features/` |
| `live_check` | `operator`; optional otherwise | Argument list run from the repository root, without a shell |
| `smoke` | Optional for every origin, the regression contract included | List of suite node ids of the smoke tests, each carrying the entry's feature marker |
| `regression` | Optional for every origin, the regression contract included | List of suite node ids of the regression tests, each carrying the entry's feature marker |

An `ordered_at` outside `operator` is checked the same way and needs a
`ledger_item` beside it.

An optional key that is present is checked the same way as a required one: a
rule id must exist, a ledger item must have the ledger form and a live check
must name a repository command.

An illustrative regression entry:

```json
{
  "features": [
    {
      "id": "front-door-seat",
      "origin": "regression",
      "ledger_item": "ledger:rig-grade-swarm/tasks/rpin1",
      "behaviour": "The front door seat is bound to a live session after every handoff.",
      "seam": "The swarm status handoff rows for the master seat",
      "tests": ["tests/test_handoff.py::test_a_successor_binds_the_master_seat"]
    }
  ]
}
```

## Test marker

Mark every listed test with `@pytest.mark.feature("FEATURE_ID")`. Class methods
use `tests/test_login.py::TestLogin::test_shared`. The validator parses the
suite source without importing it or running it, and fails when:

- a listed node does not exist as a collectable suite test;
- a listed node does not carry the marker with the entry's id;
- a marked test is listed by no entry, which includes a marker naming an id the
  map does not hold;
- a marker has no id, two entries share an id, or two feature rules share an id.

Every rule in `.semgrep/features/` must be named by an entry's `semgrep_rule`
or listed in the map's top level `unmapped_rules`. That list holds the rules not
yet mapped and may only shrink: a listed rule that an entry names, or that no
longer exists, fails the map until it is removed from the list. A test pins the list
to the rules it held when the map landed, so a grown list fails CI.

## Operator entries

Copy the operator's words from the recorded ledger source before adding an
entry. A paraphrase or an agent's requirement is not an operator order. Review
checks the quotation against its source; the validator requires the words and
source but does not authenticate an offline copy of a ledger record.

## Live checks

Live commands use a repository script with `bash`, a Python script or module
with `python` or `python3`, or an executable repository path. The validator
checks the target exists inside the repository; the Doctor runs only the entries
that carry a live check and judges the exit status, see
[Feature live checks](feature-live-checks.md). Commands must check the deployed
behaviour and return nonzero when the feature fails. They must not change
configuration or print credentials.

The seed command `bash scripts/feature_checks/semgrep-feature-tests.sh` checks
the feature fixture step in the newest finished gate run on `dev`, a dispatched
Tests run that was not cancelled and did not end skipped, as the first attempt
that only holds the place of a gate does. Pass a
run id as its optional first argument to inspect a specific run. Both the job
and its fixture step must have succeeded; a missing job fails.

## The gate

The `feature-tests` job of the Semgrep workflow runs `python -m scripts.feature_map`
in the pull request tier and prints
`Feature map: N features, all rule, test and live check links exist` when the
map is valid. Any failure exits nonzero with the reason. When changing the gate,
plant a marked test no entry lists and record a red CI run, remove it and record
green. Tests run in CI only.

## Independent type counts

The type gate also supports one count per source in `tests/type-baseline/`.
For example, the count for `hooks/example.py` lives in
`tests/type-baseline/hooks/example.py.json`. The file contains one nonnegative
integer. An empty `tests/TYPE_BASELINE.json` preserves the baseline marker.
`python -m scripts.type_gate --write` refreshes individual records and removes
records whose measured count becomes zero; the [local test guard](local-test-guard.md)
refuses it to an agent unless `AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN=true`. Legacy aggregate baselines remain
readable; the same source cannot appear in both layouts. Counts still cannot
grow against the base. Lowering a count changes only that source record.
`python -m scripts.ci_prepush --refresh-types` refreshes only the entries the
pull request type gate grades: the sources a branch changes against its merge
base with dev, their direct importers and the entries the branch's baseline
already edits, in the CI matched environment. Each count matches the full
refresh's for that source and never rises above the merge base's; every other
entry keeps its bytes, save the trailing comma of an entry that becomes the
shared baseline's last line. The gate's drift error names this command when the
base and the head both carry a baseline. It starts the type checker, so it runs
only with `AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN=true`; without it the command exits 1
and names the type proof in GitHub.
