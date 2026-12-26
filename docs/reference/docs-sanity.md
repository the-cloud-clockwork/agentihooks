---
title: Docs sanity check
parent: Reference
nav_order: 78
---

# Docs sanity check

Public docs and evidence use placeholders and documentation values only. The
docs sanity check enforces that on every push to `dev` and in the full gate.
It is project agnostic: one standard library Python script that any
repository can run.

## What it flags

| Rule | Flags | Passes |
|------|-------|--------|
| `private-ipv4` | Addresses in the RFC 1918 private ranges, the RFC 6598 shared address space and the link local range | The RFC 5737 ranges `192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`, loopback, `0.0.0.0` and public addresses |
| `email` | Any address outside reserved domains | `example.com`, `example.org`, `example.net`, `.example`, `.test`, `.invalid`, `.localhost`, no reply mailboxes, `git@` remotes and URL user names |
| `private-host` | Names ending in `.lan`, `.local`, `.internal`, `.intranet`, `.corp`, `.localdomain`, `.home.arpa` or `.ts.net` | Names with an `example` label and Kubernetes `cluster.local` names |
| `private-ipv6` | Addresses in the RFC 4193 unique local and the link local ranges | The documentation range `2001:db8::/32`, loopback `::1` and public addresses |
| `cloud-host` | Host names that encode a private address in the `ip-a-b-c-d` form, and names carrying an 8 or 17 digit compute instance id | Names that encode a documentation or public address |
| `lab-name` | The home lab by name, its repository, its domain and host names under it, matched without case | Words that only contain the name, such as `antonym` |
| `secret-value` | Password or token like values after a password, secret, token or key name, after `Bearer`, or as the password in a URL | Placeholders such as `<...>`, `$VAR`, `${{ ... }}` or a value containing `example`, `your`, `redacted` or `changeme`, keys ending in `name`, `ref`, `file`, `path` or `id`, environment variable names, paths, package versions and values under 8 characters or without both a letter and a digit |
| Token shapes | GitHub, AWS, Slack, Anthropic, OpenAI and Google keys, JSON web tokens and private key headers | Vendor sample keys that contain `EXAMPLE` |
| `keyword` | Any private keyword the caller supplies, matched without case | Everything else |

Each hit prints as `file:line: rule`. The matched text is never printed, so a
private keyword does not leak into a public CI log. Any hit exits 1; a missing
path exits 2.

## Private keywords

Names, domains and other identifiers specific to one project are not built in.
Store them one per line, or comma separated, in a repository secret, by default
`DOCS_SANITY_KEYWORDS`, or in a file outside the repository. Lines starting with
`#` are ignored. Without keywords only the built in rules run.

## Baseline

A baseline lets the check go required before every existing hit is fixed. It
holds, per file, how many `lab-name` and `keyword` hits that file already
carries; a file fails only when it carries more. Address, host and secret hits
are never held, so they fail at once.

```bash
python scripts/docs_sanity.py --write-baseline tests/DOCS_SANITY_BASELINE.json docs evidence changelog.d README.md
python scripts/docs_sanity.py --baseline tests/DOCS_SANITY_BASELINE.json docs evidence changelog.d README.md
```

The baseline only shrinks. A pull request that removes hits rewrites it with
`--write-baseline`; the unit suite requires it to match the tree exactly.
`--stale` names each number above the hits of the given pages instead of the
hits, and counts a page that is gone as one without hits:

```bash
python scripts/docs_sanity.py --stale --baseline tests/DOCS_SANITY_BASELINE.json docs/index.md
```

## Run it locally

```bash
python scripts/docs_sanity.py docs README.md
python scripts/docs_sanity.py --keywords-file ~/private-keywords.txt --exclude '*/fixtures/*' docs
python scripts/docs_sanity.py --keywords-env DOCS_SANITY_KEYWORDS docs
```

## In this repository

The [check before a push](prepush-gate.md#public-page-words-stage) scans the public
files a branch changes, with the built in rules and any keywords the environment
holds in `DOCS_SANITY_KEYWORDS`, and names each baseline number those files no
longer need. Two jobs then run the check in GitHub, both
with the private keywords of the `DOCS_SANITY_KEYWORDS` secret:

- The `private-words` job of a push to `dev` scans the files under `docs`,
  `evidence` and `changelog.d` and the root `README.md` that changed since the
  last green short run. It takes the scanner and the baseline
  `tests/DOCS_SANITY_BASELINE.json` from that base, so a push can neither weaken
  the rules that grade it nor raise its own allowance. A hit turns the
  short set red. No other job of the push gets the secret. A run that is not
  admitted to our own machines does not get it either. Without the secret only
  the built in rules run, and the job says so in a warning.
- The lint job of the full gate, the Tests workflow, scans all of those files.
  It takes the scanner and the baseline from the protected grader checkout of
  the base; only while the base lacks the scanner does it run the graded
  commit's own copy. A red scan turns the lint job red.

Workflow, chart and deployment files that must carry real addresses are not
scanned.

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `private-ipv4` on a sample address | Use `192.0.2.x`, `198.51.100.x` or `203.0.113.x` |
| `email` on a sample address | Use `user@example.com` |
| `private-host` on a sample host | Use a name under `example.com` or `example.internal` |
| `lab-name` on a page | Describe the deployment generically, such as "the cluster" or "the deployment repository" |
| `cloud-host` on a node name | Use a placeholder such as `redacted-node-1` |
| `secret-value` on a sample | Use a placeholder such as `<token>` or `$API_TOKEN` |
| `keyword` with no visible cause | Compare the line against the private keyword list where it is stored; the log never shows the keyword |
