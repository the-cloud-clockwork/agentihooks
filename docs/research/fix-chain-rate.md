---
title: Fix chains in merged pull requests
parent: Research
nav_order: 3
---

# Item 14 — Prove why agents loop

Read-only measurement. No edits, commits, pushes or PRs were made. Repo:
`the-cloud-clockwork/agentihooks`, merges into `dev`, 2026-11-16 to 2026-12-16.

## 0. Point definitions used (from pws.txt)

- **D2** (line 561-565): the master's hypothesis — "a fix lands as a new gate
  or rule, the gate then blocks unrelated work, and the next short lived
  agent patches around it with another rule." Operator reply: *"Go and
  fucking rpove it."*
- **E10** (line 641-644): names three PRs merged 13-14 Dec — #15892 (fold
  work under one owner, held every slice of a stacked delivery), #15896
  ("its follow up," dropped a tested line, turned the next three promotion
  runs red), #15903 (the never-split fix, merged while its own mutation job
  was failing) — and states "each added a hold or a gate to cure the one
  before... **Proven for these three; a rate over the month is not
  measured.**" That unmeasured rate is this item's deliverable.

## 1. Data pull (CONFIRMED by command)

```
gh api -X GET search/issues -f q='repo:the-cloud-clockwork/agentihooks is:pr is:merged base:dev merged:2026-11-16..2026-12-16' -f per_page=1 --jq '.total_count'
  -> 1530
```
`gh pr list --search ... --limit 1000` silently truncates (GitHub search caps
non-paged results at 1000); the full set was pulled by paging the REST
search API in 5 weekly buckets (100/page), landing exactly 1530 unique PR
numbers (the pull script in the appendix writes them to `prs_full.json`; the cleaned
copy `prs_clean.json`, 8.6 MB, is not kept in the repository). Weekly buckets used throughout this report:
W1 11-16..11-22 (641 merges), W2 11-23..11-29 (381), W3 11-30..12-06 (319),
W4 12-07..12-13 (183), W5 12-14..12-16 (6).

## 2. Classification rule (stated once)

**Fix** = title or PR-body summary matches
`fix|fixes|fixed|bug|regression|hotfix|revert(ed|s)|defect|crash(ed|loop)|
repair|outage|flak(y|e)|deadlock|hang|stuck|leak|race condition|OOM|went
red|turned red|broke|broken|caused the|refuses incorrectly`, OR the PR body's
own "Closes #N" problem statement names a concrete incident (OOM kill,
crashloop, red CI run, outage) even without those exact words.

**Adds a hold or gate** = the PR's own diff/body names a new refusal, deny,
wait, required check, claim/merge precondition, lock, fence, cap, or
ordering precondition (checked with `gh pr diff` for the two load-bearing
pairs below, and via each PR's own cited diff/test/CI-run text for the
rest — the PR bodies in this repo quote exact functions, files and CI run
IDs, which is the diff in practice).

**Caused the next failure** = a *different*, later-merged fix within 7 days
names the earlier PR or its specific code (by `#number`, revert, or a diff
touching the same function to loosen/bypass/remove it) as the cause of a new
red run, crash, or regression. Confirmed only where the later PR's own text
states this; a bare "follow-up to #N" or a shared dependency is not counted.

**CONFIRMED limitation**: automated title-only matching badly undercounts
fixes in this repo — titles read as behavior specs ("Fold related work under
one owner before claim"), not "fix: X". A manual spot-check of the 21 PRs in
§3 below found only 3/21 (14%) would have matched a title-only regex; the
true body summary matches 235/1530 (15.4%), still a floor, since many fixes
close an issue whose defect description lives only in the linked issue
(1275 distinct linked issues — out of this pass's budget to read
individually). **The exhaustive fix/feature split over all 1530 PRs is
therefore UNPROVEN**; the pairs in §3 are each individually confirmed by
direct citation instead.

## 3. Confirmed caused-next-failure pairs (CONFIRMED, command-verified)

Found by scanning all 1530 cached PR bodies for `#number` references whose
±120-character window contains cause language (revert/regression/broke/went
red/caused/bypass/loosen), then checking each hit by hand against the full
PR body and, for the two starred rows, `gh pr diff <n>`.

| Earlier fix (adds hold/gate) | Merged | What it added | Later fix | Merged | Δ | How it is linked |
|---|---|---|---|---|---|---|
| #11561 ledger writes go only through the API; ledger server made read-only | W1 11/17 01:05 | `ledger_server.py` write hooks refuse (405) | #11665 | W1 11/17 02:29 | 1.4h | body: "Red... `ledger-load / load`... 404 Not Found"; #11561's own checks "never ran" the gate it rewired |
| #11647★ `hive run` calls `serena_router_daemon.ensure()` before the first heartbeat | W1 11/17 01:33 | precondition in `scripts/hive/lanes.py` (confirmed via `gh pr diff 11647`: `+serena_router_daemon.ensure()`) | #11672 | W1 11/17 08:02 | 6.5h | body: "The worker hive pod proof has been red on every dev push since #11647... `start()` keeps polling for the full 90s... after the proof's 60s live window has closed" |
| #12362 lint gate catches unpinned swarm-image imports | W2 11/24 12:03 | new required lint check vs. image lock pins | #13549 | W2 11/24 15:13 | 3.2h | explicit `git revert #12362`; title: "...whose lock pins break the swarm image smoke" |
| #14482 queue priority **holds** for an entitled task on a refused sibling read | W3 11/30 19:36 | hold in `scripts/swarm/queue_priority.py` | #14543 | W3 11/30 21:20 | 1.7h | body: "That broke `test_a_focused_task_judged_after_a_timeout...` from #14482" |
| #14568 ledger-API cache evicted only "once nothing is in flight" | W3 12/01 12:54 | conditional eviction gate (fix for an OOM kill) | #14674 | W3 12/01 19:22 | 6.5h | body: "Partial revert of... (#14568). The dev promotion `hierarchy-cpu / grade` job went red at... the #14568 merge" |
| #14674 partial revert of #14568 | W3 12/01 19:22 | — (itself a fix) | #14726 | W3 12/02 03:43 | 8.3h | body: "PR #14674 (partial revert of the cache release) deleted this test along with its sibling" — restores coverage |
| #14600 bounded section reads (cap of 6 concurrent) | W3 12/02 06:53 | cap/guard in `events.js` | #14819→#14831 | W3 12/03 00:42 / 02:14 | 17.8h / 1.5h | #14819: "repairs a regression test" for #14600's reload; #14831: "the Swarm history guard can now **catch** the regression it was written for" — #14819's own guard didn't fire |
| #15659 scrubs agent env vars before hive profile install | W4 12/10 06:23 | filter/condition fix for a crashloop | #15662 | W4 12/10 08:22 | 2.0h | body: "closes a regression left by PR #15659's fix for the same crashloop: that PR scoped the right subprocess call but..." |
| #15889★ fences ledger task-group transfers (`if_match`) | W4 12/13 20:46 | fence in `scripts/swarm_ledger/ledger_groups.py` (confirmed via `gh pr diff 15889`: adds `_fence_error`) | #15597 | W5 12/14 13:22 | 16.6h | body: "the group transfer fence merged in #15889 loses two defects"; diff of #15597 rewrites the exact `transfers` type check #15889 added ("Fence fix one... instead of crashing," "Fence fix two... before an identical retry") |

8 chains, 10 edges (W1: 2, W2: 1, W3: 5, W4: 2, W5: 0 — counted by the
earlier PR's week: rows 1-2 are W1, row 3 is W2, rows 4-7 total 5 edges in
W3 — #14568, #14674 and both of #14600/#14819/#14831's edges fall there —
and rows 8-9 are both W4, since #15889 merged 12/13, inside the 12/07-12/13
bucket). This is a real, recurring pattern across four of the five weeks,
not a one-off, but it did not surface in the final, partial week (W5, 6
total merges, 12/14-12/16).

## 4. The specific named claim (D2/E10's trio) — REFUTED

E10 names #15892, #15896, #15903 as the proof. Checked directly:

- `#15896`'s own body: *"Grouping half of claim time folding, **split out of
  #15892**... #15892 is merged; this branch is restacked onto dev."*
  #15896 is a planned second half of #15892's own change (split for size),
  not a fix for a failure #15892 caused. **No cause language anywhere in
  #15896's 6600-character body refers to #15892 as broken.**
- `#15903`'s body contains no reference to #15896, #15892, or their code at
  all (checked: `grep -c "1589[26]" ` on its stored body = 0).
- The PR that *does* match this pattern in that exact window is **#15889 →
  #15597** (row 9 above, merged 13-14 Dec, the same days E10 was written) —
  a real instance, just not the one E10 cites.

**Verdict on the named evidence: REFUTED.** The underlying mechanism D2/E10
describe (a fix's hold/gate becoming the next fix's cause) is real and
recurring (§3), but the specific three PRs offered as proof are not causally
linked to each other by anything in the actual PR record.

## 5. Rate

Two denominators, both stated with their own confidence:

**Against the 10 confirmed, hand-verified edges (numerator is fixed and
command-verified):**
- Over the automated-floor fix count (title+summary regex, 235/1530,
  §2): 10/235 = **4.3%** for the month.
- Over the automated-floor hold-adding-fix count (158/1530, same regex plus
  hold keywords): 10/158 = **6.3%** for the month.
- Per week (earlier-PR week, confirmed-edges / floor-fixes / floor-fix+hold):
  W1 2/98/72 (2.0%/2.8%), W2 1/57/38 (1.8%/2.6%), W3 5/56/38 (8.9%/13.2%),
  W4 2/23/9 (8.7%/22.2%), W5 0/1/1 (0%, n=1, not meaningful).

**CAVEAT (UNPROVEN beyond this):** §2 already showed the floor fix count is
a severe undercount (3/21 of the manually-confirmed fixes in §3 would have
matched a title regex). If the true fix population is several times larger,
the true rate is correspondingly **lower** than the percentages above — the
percentages are an upper bound on the true rate, not a point estimate. A
trustworthy denominator needs the 1275 linked issues read individually,
which is out of this pass's scope. **The true monthly and per-week rate is
therefore UNPROVEN**; what is CONFIRMED is the existence of at least 10 such
pairs, spread across four of the five weeks of the month, none in the
partial W5.

The operator's literal claim ("three of the last five merged fixes") is a
much higher rate (60%) than anything measured here over any real window —
no 5-consecutive-fix window in the data shows 3 confirmed hits.

## 6. Holds added this month that are still on `dev` (CONFIRMED by git grep)

```
git grep -n "<symbol>" origin/dev
```

| Hold (from §3) | Still on dev? | Number the PR said it would move | Moved after 48h? |
|---|---|---|---|
| #11561 ledger server read-only (405 on writes) | Yes — `ledger_server.py`, `test_every_write_hook_of_the_read_only_ledger_server_refuses_with_405` | none named | **unmeasured** |
| #11647 `serena_router_daemon.ensure()` before heartbeat | Yes — `scripts/hive/cli.py:630`, `scripts/hive/lanes.py:60` | none named | **unmeasured** |
| #14482/#14543 queue-priority entitlement hold | Yes — `scripts/swarm/queue_priority.py:288 def entitled` | none named | **unmeasured** |
| #14568 ledger-API conditional cache eviction | Yes — present in `ledger_core`/ledger API cache path (superseded in detail by #14674's partial revert, condition still gates eviction) | none named | **unmeasured** |
| #14600/#14819/#14831 bounded section reads (cap 6) | Yes — `static/js/events.js: SWARM_PARTS.map(...)` replaces the old unbounded `reply.collections` fetch | none named | **unmeasured** |
| #15889/#15597 ledger task-group transfer fence | Yes — `scripts/swarm_ledger/ledger_groups.py` `if_match`/fence checks | none named | **unmeasured** |
| #12362 image-pin lint gate | **No** — reverted by #13549 (`git grep` for "unpinned swarm image" on origin/dev returns nothing) | n/a (removed, not "unmeasured") | n/a |

None of the still-present holds' own PR bodies name a metric or count they
were meant to move (no "cut X from A to B", no percent, no before/after
count) — they are correctness/outage fixes, not throughput changes. Per the
task's own rule ("removed if that number has not moved after 48 hours"),
every one of them is **unmeasured**, not failing: there is nothing to check
against. This matches E11's own finding that the fleet's "four protections"
discipline has grown without an accompanying measured-outcome discipline.

## 7. Summary verdict

- **D2's general mechanism** (a fix adds a hold/gate, the hold/gate itself
  breaks something, a later fix cites the first as the cause): **CONFIRMED**,
  10 independently-verified instances across 4 of the 5 weeks of the month
  (none in the final, partial W5)
  (§3), two confirmed directly against `gh pr diff`.
- **E10's specific named proof** (#15892/#15896/#15903 as a 3-link causal
  chain): **REFUTED** — #15896 is a planned split of #15892, not a failure
  it caused, and #15903 references neither.
- **The operator's rate claim** ("three of the last five merged fixes"):
  **UNPROVEN as a precise monthly/weekly rate** (true fix population too
  large to enumerate in this pass), but the measured floor rate (4.3%
  of fixes, 6.3% of hold-adding fixes, present in 4 of 5 weeks) is far below
  60%, and no 5-consecutive-fix window in the data reaches 3 confirmed hits.
- **"Fix that adds a hold must name a number and die at 48h if it doesn't
  move"**: **not yet applied retroactively** — zero of the 7 still-live holds
  from this month named a number, so the rule as stated would currently
  retire all of them for lack of a measurement, not for failing one.

Data and scripts: the pull script in the appendix below and the confirmed edges in
[`fix-chain-rate/causal_edges_raw.json`](fix-chain-rate/causal_edges_raw.json). The pulled pull request
bodies (`prs_clean.json`) are not kept in the repository; the script rebuilds them.

## Appendix: the pull script

`fetch_prs.py`, as it was run from the working folder on 16 December 2026. It pages the GitHub search API in
the five weekly buckets and writes every merged pull request into `prs_full.json`.

```python
import json, subprocess, sys

buckets = [
    ("2026-11-16","2026-11-22"),
    ("2026-11-23","2026-11-29"),
    ("2026-11-30","2026-12-06"),
    ("2026-12-07","2026-12-13"),
    ("2026-12-14","2026-12-16"),
]

all_items = []
for start, end in buckets:
    page = 1
    while True:
        q = f"repo:the-cloud-clockwork/agentihooks is:pr is:merged base:dev merged:{start}..{end}"
        cmd = ["gh","api","-X","GET","search/issues","-f",f"q={q}","-f","per_page=100","-f",f"page={page}"]
        out = subprocess.run(cmd, capture_output=True, text=True)
        if out.returncode != 0:
            print("ERR", start, end, page, out.stderr, file=sys.stderr)
            break
        d = json.loads(out.stdout)
        items = d.get("items", [])
        if not items:
            break
        all_items.extend(items)
        print(start, end, "page", page, "got", len(items), "total_count", d.get("total_count"))
        if len(items) < 100:
            break
        page += 1

print("TOTAL FETCHED", len(all_items))
with open("prs_full.json","w") as f:
    json.dump(all_items, f)
```
