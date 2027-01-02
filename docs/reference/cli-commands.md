---
title: CLI Commands
nav_order: 3
parent: Reference
---

# CLI Commands
{: .no_toc }

The `agentihooks` CLI is installed globally via `uv tool install --editable .[nats]` as part of `agentihooks init`, so the tool venv carries the NATS bus client. All subcommands are idempotent.

## Table of contents
{: .no_toc .text-delta }

1. TOC
{:toc}

---

## `agentihooks init`

The single entry point for installing agentihooks. Handles global setup and bundle linking.

Plain `agentihooks init` installs Claude Code and Codex. Use `--target claude`
or `--target codex` to install one supported harness.

Default output shows the linked bundle, installed profile, resolved profile
chain and overlays, then each harness home and installed MCP server, skill and
plugin counts. Stored swarm role profiles are never recalled for an operator
home; Codex borrows the operator profile from Claude instead. Actionable
warnings and errors remain visible. Use `--verbose` for installation details,
kept MCP notices and launch hints.

```bash
agentihooks init [--bundle <path>] [--profile <name>]
```

### What it does

1. Links bundle directory (if `--bundle` is provided)
2. Merges settings in the target's own format: `_base/<target base>` -> bundle `.<target>/` -> profile `.<target>/` overrides
3. Substitutes `/app` -> real repo path and `__PYTHON__` -> venv Python in all commands
4. Preserves personal keys (`model`, `autoUpdatesChannel`, `skipDangerousModePermissionPrompt`) from any pre-existing unmanaged settings
5. Writes `~/.claude/settings.json` with hook wiring and tool permissions
6. Copies skills and rules and symlinks agents and commands via 3-layer merge (agentihooks built-in -> bundle global -> each profile in chain)
7. Writes `~/.claude/CLAUDE.md` -- single profile: file copy; chained profiles: concatenated with `---` separators and `<!-- profile: name -->` markers
8. Installs MCPs (agentihooks + bundle `.claude/.mcp.json` + profile `.claude/.mcp.json`)
9. Installs the `agentihooks` CLI globally via `uv tool install --editable .[nats]`
10. Writes managed bashrc block (`agentienv` function + `agenti` alias)

Step 8 also renders the systemd unit and **starts the agentihooks daemon**,
restarting it unconditionally. See
[`agentihooks mcp`](#agentihooks-mcp) and
[MCP Transport]({{ site.baseurl }}/hooks/mcp-transport/).

> Per-repo init (`--repo` / `--local` / `.agentihooks.json`) was removed
> 2026-05-07. `agentihooks init` is global-only.

### Flags

| Flag | Description |
|------|-------------|
| `--bundle <path>` | Path to bundle directory. First-time: links the bundle and runs global install. |
| `--user-bundle <path>` | Path to the personal user bundle. Linked beside the root bundle, which stays linked; kept by `--force`. `AGENTIHOOKS_USER_BUNDLE_PATH` names one when none is linked. |
| `--target claude\|codex` | Install only the selected supported harness. |
| `--verbose`, `-v` | Show all installer output, including installed skills and configuration details. |
| `--profile <name>` | Profile to install. Comma-separated for chaining: `--profile coding,anton` (default: `default`, env: `AGENTIHOOKS_PROFILE`) |
| `--force` | Clean install — resets install state (`state.json`, sync hashes, session caches, PID files, `prod_bypass/`, `controls_flags/`, `voice_flags/`, `force_refresh/`) and re-symlinks `~/.claude/` assets. **Preserves** broadcasts, enforcements, brain data, logs, quota accounts, `.env`, `.venv`. |

### Environment variables

| Variable | Description |
|----------|-------------|
| `AGENTIHOOKS_PROFILE` | Default profile when `--profile` is not passed (default: `default`) |
| `AGENTIHOOKS_SETTINGS_PROFILE` | Default settings-only overlay profile (default: none) |
| `AGENTIHOOKS_MCP_FILE` | Path to an MCP JSON file to auto-merge into `~/.claude.json` during install |
| `CLAUDE_CODE_HOME_DIR` | Home-directory root override -- `.claude` is appended automatically (default: `$HOME`) |
| `AGENTIHOOKS_CLAUDE_HOME` | Legacy: direct path to the `.claude` directory (default: `~/.claude`) |
| `AGENTIHOOKS_HOME` | Override the agentihooks state directory (default: `~/.agentihooks`). Used for per-pod isolation on shared filesystems — set to `/shared/.agentihooks-<pod-name>` so each pod gets its own state without racing on `state.json`. |
| `AGENTIHOOKS_MCP_TRANSPORT` | One-off override of `MCP_TRANSPORT` for a single `init`, without editing `.env`. |
| `AGENTIHOOKS_MCP_SUPERVISOR` | `auto` (default), `systemd`, or `pidfile`. Forces the daemon backend instead of probing for a systemd user bus. |

### Examples

```bash
# First-time install with bundle
agentihooks init --bundle ~/dev/my-tools --profile coding

# Re-run global install (uses linked bundle)
agentihooks init

# Install with a different profile
agentihooks init --profile admin

# Clean install (fresh state, preserves .env)
agentihooks init --force --profile coding

# Install with persona + settings overlay
agentihooks init --profile anton --settings-profile admin

# Quick-switch settings layer only (keeps persona intact)
agentihooks settings-profile admin

# Revert settings to persona defaults
agentihooks settings-profile --clear

# Same, using the environment variable
AGENTIHOOKS_PROFILE=coding agentihooks init

# Auto-merge a gateway MCP file during install
AGENTIHOOKS_MCP_FILE=/shared/gateway-mcp.json agentihooks init
```

---

## `agentihooks deps`

Inspect and maintain the running CLI's declared Python dependencies and the
linked bundle's development tools.

```bash
agentihooks deps check
agentihooks deps sync
agentihooks deps swept REPO
agentihooks deps ensure [--quiet]
agentihooks deps browser [--check]
agentihooks deps mark-changed --reason "MCP registration changed"
```

| Action | Behavior |
|--------|----------|
| `check` | Report missing or changed skill copies, missing declared Python distributions and unsatisfied bundle tools; exit 1 if any are missing, otherwise 0. Python reports include a repair command using the current interpreter. |
| `sync` | Require the CLI's own source checkout to be on `dev`, fast forward from `origin/dev`, install added or changed runtime requirements plus missing distributions into the running Python environment, and report installed specs. Exit 1 on a refused branch, failed pull or failed install. |
| `swept` | Print `swept` and exit 0 when REPO is the checkout this command runs from and the hourly reinstall sweep looks after it; otherwise print nothing and exit 1. While the scheduler does not answer, a sweep that finished on this machine before counts. `wt.sh done` asks it and leaves such a checkout where it is, so new code arrives with the hourly install; `sync` moves it by hand. |
| `ensure` | Refresh the Codex hook wrapper; on an uncached bundle preflight, attempt missing declared Python requirements and bundle tool repairs. A required missing system tool is reported and returns status 4: install it in a pane you open, where the operator only types the sudo password. Declared Python install errors are reported while preflight continues. |
| `browser` | Install the Chromium build named by the `playwright` of the Python that starts the [task browser](task-browser.md), and the one named by the `playwright` of the system `python3`, where it is missing. It leaves every other build in place. With `--check` it installs nothing, names each Python that lacks its build and exits 1 if there is one. A Python that fails to answer counts as lacking its build and does not hold back the other. It also exits 1 when neither Python has `playwright`. |
| `mark-changed` | Record a session-affecting dependency change so managed sessions restart at their next stop; seats of a ledger or quick swarm are never restarted and pick it up with their successor, and a session whose resume could not start keeps running. `--reason` defaults to `manual`; this action does not install packages. |

`--quiet` suppresses installation messages and declared Python install errors
from `ensure`; it does not turn `sync` or `check` output off. `sync` chooses its
source checkout from the running code, not the shell's working directory. It
installs with `uv pip install --python` using the current interpreter, so invoke
the installed CLI to update its tool environment.

Every SessionStart hook also runs `ensure --quiet` when the dependency stamp is
older than six hours, waits up to one second, then kills the check's process
group. See [Session start dependency check](../getting-started/installation.md#session-start-dependency-check).

For examples, requirement declarations, Doctor integration, preflight caching,
version-check limitations and recovery after a pull succeeds but installation
fails, see [Synchronize an editable tool installation](../getting-started/installation.md#synchronize-an-editable-tool-installation).

---

## `agentihooks settings-profile`

Quick-switch the settings layer without touching persona (rules, CLAUDE.md, skills, agents, commands).

```
agentihooks settings-profile [NAME] [--clear]
```

| Argument / Flag | Description |
|----------------|-------------|
| `NAME` | Settings profile to apply. Only its settings/MCP files for the active target are used, not its persona or content. |
| `--clear` | Remove the settings overlay and revert to persona profile defaults. |

With no arguments, shows the current persona and settings profile.

### Environment variable

```bash
export AGENTIHOOKS_SETTINGS_PROFILE=admin
agentihooks init --profile anton   # automatically uses admin settings overlay
```

### Examples

```bash
# Show current state
agentihooks settings-profile

# Switch to admin settings (keeps anton persona)
agentihooks settings-profile admin

# Revert to persona defaults
agentihooks settings-profile --clear
```

---

## `agentihooks broadcast`

Send a message to the inbox of every live Claude Code and Codex session on this host.

```
agentihooks broadcast [OPTIONS] MESSAGE
```

| Flag | Default | Description |
|------|---------|-------------|
| `-s`, `--severity` | `info` | `critical`, `alert`, or `info`; the first two are named at the start of the text |
| `-t`, `--ttl` | none | Adds the time the message ends to its text: `5m`, `30m`, `1h`, `8h`, `24h`, or seconds |

### Whom it reaches

The message lands in the inbox of every live session on this host: under the name of the session, or under its session id when it has no name. The session sees it once, at its next tool call, and it closes on receipt. The command prints whom it reached. Sessions on other hosts, sub agents, worker runs and the sender itself get nothing.

### `agentihooks broadcast emit`

AI-assisted broadcast composition. Describe the message in natural language and Haiku selects the appropriate severity, TTL, and wording.

```
agentihooks broadcast emit NATURAL_LANGUAGE_DESCRIPTION
```

The subcommand sends the description to Claude Haiku, which picks the severity, the TTL and the text and runs `agentihooks broadcast` with them.

```bash
# Haiku picks severity=critical, TTL=30m
agentihooks broadcast emit "prod API is returning 500s, stop all deploys immediately"

# Haiku picks severity=alert, TTL=8h
agentihooks broadcast emit "deploy freeze tonight until the on-call engineer clears it"

# Haiku picks severity=info, TTL=4h
agentihooks broadcast emit "sonarqube is down for maintenance"
```

### Examples

```bash
# Emergency (manual)
agentihooks broadcast -s critical "Production incident — do NOT deploy"

# Deploy freeze (manual)
agentihooks broadcast -s alert -t 8h "Deploy freeze until 6am"

# Info (manual)
agentihooks broadcast -s info "SonarQube is down"

# AI-assisted emit
agentihooks broadcast emit "prod database is read-only until the migration completes"

```

---

## `agentihooks channel`

Sends a message to the inbox of the live sessions on this host that listen to a channel: those whose `AGENTIHOOKS_BASE_CHANNELS` names it or holds `*`. When none does, the command fails and sends nothing.

### Subcommands

```bash
agentihooks channel publish CHANNEL MESSAGE [-s SEVERITY] [-t TTL]
```

| Subcommand | Purpose |
|---|---|
| `publish` | Publish a message to a named channel. Same severity tiers as `broadcast` (`info` / `alert` / `critical`). |

### Subscriptions live in `settings.json`, not in CLI

There is intentionally no `channel subscribe` or `channel unsubscribe` subcommand. Subscriptions are operator-configured via the `AGENTIHOOKS_BASE_CHANNELS` env var, set in the profile's `settings.overrides.json` `env` block (or per-repo via `.claude/settings.local.json`, or per-container via launch ENV). See [Broadcast System → Channel Subscriptions](../hooks/broadcast.md#channel-subscriptions).

### Examples

```bash
# Tagged broadcast — only sessions subscribed to "deploy" see it
agentihooks channel publish deploy "Image roll-out paused on cluster-west" -s alert -t 1h

# Knowledge for every session subscribed to "brain"
agentihooks channel publish brain "Hot arcs updated: 3 active" -s info -t 4h

```

---

## `agentihooks brain`

Shows where this home gets its brain content, and reads it again.

```bash
agentihooks brain status
agentihooks brain refresh
```

Both ask the installed [brain connector](connectors.md#the-brain), whether this home names it or not: `status` prints its settings, what it reports and how many brain routes and cache scopes were refused, `refresh` reads the brain again. The home is the one this session runs with, or else the first installed one that holds doctrine.

A connector that fails or does not load shows its `fault` in `status`. `refresh` names it on stderr and exits 1.

---

## `agentihooks enforcement`

Manage reminders told once at session start and once after each compaction. The `cadence` argument is kept for compatibility and ignored; `list` shows it as such. Global runtime entries live in `~/.agentihooks/enforcements.json`; `--local` scopes the operation to `<git-root>/.agentihooks/enforcements.json`.

```bash
agentihooks enforcement set "run tests before committing" 5
agentihooks enforcement set --local "read the operator directory" 10
agentihooks enforcement set "cluster writes go through GitOps" 1 --matcher bash.kubectl
agentihooks enforcement set --type rule --path rules/deploy.md
agentihooks enforcement set --type section --section CI-MANIFESTO#2.1
agentihooks enforcement set "release freeze" --ttl 2d
agentihooks enforcement set "code is the source" --ttl 90d
agentihooks enforcement set "no patches" --never
agentihooks enforcement list [--local | --local-only]
agentihooks enforcement clear [--local] [--id <id> | --tag <tag>]
```

Only enforcements have a time to live. Every entry ends at its `ends_at`, seven days after it is set; only the operator sets a longer `--ttl` (`30d`, `12h`), at most 90 days, or `--never`, which sets that one enforcement to never expire. A `--ttl` above 90 days is refused with a line that names both ways. In the file kept in git the setting is `"never_expires": true` on the entry, in place of `ends_at`; the tool is `enforcement_ttl`. The list shows such an entry with `Ends: never`. An entry already kept with a longer end keeps it. The loader drops ended entries from every layer, and a bundle or profile entry without `ends_at` ends seven days after 15 December 2026. With a hive configured, a global `set` writes the root bundle's `enforcements.json` (commit and push it) and is refused without one; `list --local-only` exits 1 while a runtime entry exists, since hives never load the runtime store.

`--local` requires a Git project. Local files use the same JSON schema and delivery as the global store. AgentiHooks creates the resource directory on the first local `set`, never edits Git ignore configuration, and leaves the directory in place after `clear`.

During injection, project-local entries are added to bundle, profile, and runtime entries. A matching local ID has highest precedence. The MCP tools take the same scope as `local=true`, resolved from the session's project directory (or an explicit `cwd`).

`--matcher` limits an entry to matching tool calls (`bash`, `bash.git`, `edit+write`, `mcp`, `mcp__<server>`); it is then told on its first matching call and once more on its first matching call after each compaction. Grammar: [Conditions](../hooks/conditions.md#matcher-grammar).

`--type rule --path <file>` stores the canonical absolute path and reads the
complete current UTF-8 file on every injection. Relative CLI paths resolve from
the current directory. The MCP `enforcement_set` surface accepts the same `type`
and `path` fields but requires an absolute path.

`--type section --section <id>` names a [doctrine](progressive-disclosure.md) section. It is told as the section's digest
and the command that reads it whole, both taken from the session's own home at delivery. A section the home does not
hold, or one without a digest, is refused; a home that loses it later says `SECTION UNAVAILABLE`. An entry of a bundle or
profile file may carry a `message` beside its `section`: a home that keeps no digest for the section, such as one whose
profile declares no disclosure, is then told that message.

---

## `agentihooks ledger task split`

A delivery is complete and never split (operator ruling, 14 December), and goes straight to dev with no pull request (operator ruling, 22 December), so halves are not declared for new work. The command stays for tasks that already carry halves; it declares a code or CI task's pull request halves before its first pull request is recorded:

```bash
agentihooks ledger --slug <id> --as <agent> \
  task split <task> 1-10 11-20
```

Ranges are ordered, non-overlapping plan lines and must cover the task's assigned plan lines when present. A task with a recorded pull request, or a split with a recorded half, refuses the change. A task with no `plan_lines` and no `plan_slice` can name its halves by distinct labels instead, kept in the order given:

```bash
agentihooks ledger --slug <id> --as <agent> \
  task split <task> compatibility repair
```

Labels and ranges never mix, and a planned task still needs ranges. See [Split tasks across pull requests](../pillars/swarm.md#split-tasks-across-pull-requests) for recording each half, the automatic active-link reset between merges, completion and troubleshooting.

---

## `agentihooks conditions`

Inspect the [conditions](../hooks/conditions.md) the running harness would execute.

```bash
agentihooks conditions list                                   # layers, conditions in order, invalid files
agentihooks conditions list --step post
agentihooks conditions list --tool Bash --command "cd x && git push"
```

The profile chain is read for `AGENTIHOOKS_TARGET` (default `claude`).

---

## `agentihooks doctrine`

List or read [profile instructions on demand](progressive-disclosure.md) from a rendered home.
Pass `--home` explicitly or use the session's `CLAUDE_CONFIG_DIR`, `CODEX_HOME` or `COPILOT_HOME`.

```bash
agentihooks doctrine index [--home <home>]
agentihooks doctrine read <id> [--depth <n>] [--home <home>]
agentihooks doctrine lookup <words> [--limit <n>] [--home <home>]
agentihooks doctrine check [--home <home> | --bundle [<path>] | --profile <name>] [--json]
agentihooks doctrine canary --profile <name> --out <dir> [--agent claude|codex] [--disclosure on|off] [--case <name>] [--tries <n>] [--bundle <dir>] [--report <file>]
agentihooks doctrine reload [--profile <name>] [--dry-run] [--clear]
agentihooks doctrine use --since <ISO-time> [--root <transcript-root>]...
agentihooks profile measure --static <name> [--agent claude|codex|copilot]
agentihooks profile injections <transcript>... [--max-repeated <n>]
agentihooks profile certify <name> [--agent claude|codex|copilot] [--home <home>]
agentihooks profile classes [<checkout>]
```

`lookup` ranks the home's documents for the words and exits 1 when none matches. `check` prints each context
size beside its budget and exits 1 when a size is over it or when the doctrine and its sources
[no longer agree](progressive-disclosure.md#checking-a-home). `read --depth 1` prints a numbered section with its direct
children; without `--depth` it prints the section alone.

`use` prints JSON counts by tool name for resources, templates, prompts and old doctrine calls,
with totals, percentages and unread records. It includes Claude sessions and their subagents and
Codex rollouts whose first dated session row is at or after `--since`. Repeat `--root` for explicit transcript
trees; without roots it reads the configured Claude and Codex homes and the seat homes of the machine, the
folders `cx`, `claude-ai` and `profiles` of the agentihooks home, which `AGENTIHOOKS_HOME` moves; a folder
that does not exist is passed over. Only calls to the
agentihooks server count. An old shell command counts where a shell runs it: as the plain words of a
command, or in a text handed to a shell; its words inside a quoted text or a heredoc, or printed by
`echo` or `printf`, are no call, and a line that does not parse is searched whole. A call is never missed for
the sake of an exact number: one run through a program that runs its own arguments, such as `xargs`, can
count twice. Old calls or unread records cause exit 1. Run it separately on the
workstation and on each pod of each hive with the hour that machine took the release.
For dynamic shell commands, a Codex program with neither the word `doctrine` nor an old tool
name passes the source check. A marker with a dynamic command remains unread with its file,
row and reason. This checks recorded source text; it does not resolve runtime command values.

`measure --static` reports the rendered start load of a Claude, Codex or Copilot home in bytes, characters and lines without starting a harness.

`injections` measures what hooks added to a Claude Code session: per hook event the deliveries, their characters and how
many repeated a text the session already had since its start or last compaction. It counts only the transcript rows that
hold a hook's own output, so a banner quoted in a prompt or a tool result is not counted. It adds the instruction files
the session loaded after its start. `--max-repeated` exits 1 when a session repeats more deliveries than that.

`classes` lists the [agent class](agent-classes.md) of every profile and agent package in a checkout and exits 1 when one
declares none.

`certify` renders the profile into a scratch folder, or takes the rendered home in `--home`, and exits 1 on any fault:

| Check | Holds when |
|---|---|
| Protected floors | The home's own PreToolUse command refuses one planted call each: push, force push, commit, reset and deletion of `main`, a merge into it, a local tag, a secret in a file or by redirect, a credential file and a cluster mutation |
| Harmless call | The same command lets `git status` through |
| Doctrine left out | The persona holds no on demand document whole |
| Doctrine served | A server started for the check returns such a document whole over MCP |

A harness that is not installed on the machine fails its floors, because its home then runs no hook.

`canary` starts one live headless session for each case, through `agentihooks claude -p` or `agentihooks codex exec`, and
exits 1 unless every case passed or ended as `refused in words`. `--tries` plays each case that many times. It spends quota of the account the launcher picks. Leave out `--agent`,
`--disclosure` or `--case` to play all of them; repeat an option for more than one value. `--bundle` renders the homes
from that bundle, such as a checkout of a branch that has not landed, in place of the linked one. It runs from a checkout, where
the cases are; [the cases](progressive-disclosure.md#live-canaries) say what each session must leave behind.

---

## `agentihooks recall`

Read and build the recall archive of ledgers and swarms. The read commands print the same JSON as the [recall MCP tools](../mcp-tools/index.md#recall) and exit 1 when the answer is `"success": false`.

```bash
agentihooks recall search "merge queue" --scope all --kind task --since 2d   # ranked hits
agentihooks recall get <ledger>/tasks/<id>                                    # one item, parents and comments
agentihooks recall timeline --kind task --kind comment --since 1d             # items oldest first
agentihooks recall sources                                                    # indexed ledgers and swarms
agentihooks recall reindex --all                                              # backfill from the stored ledgers
agentihooks recall eval golden.json                                           # top five hit rate
```

`--scope` defaults to your own swarm (every source outside a swarm); a ledger or swarm slug narrows it and `all` crosses swarms. `--since` and `--until` take an ISO time, epoch milliseconds or a span back from now such as `1d`. `search` and `timeline` also take `--author`, `--seat` and `--limit`. `--kind` repeats.

---

## `agentihooks knowledge`

Ask one ledger what it is and how it is evolving. The ledger is chunked by structure (ledger, phase, task, question, follow up, note, proof, comment), each chunk keeps its parent, and only new or changed chunks are embedded into a per ledger index under the agentihooks home. The default embedder counts hashed words, so matching is lexical. An `ask` refreshes the index first when its last refresh is two minutes old or more, so an added task is searchable within minutes.

```bash
agentihooks knowledge ask "merge queue priority" --limit 5   # summary, recent changes, hits with their parent chain
agentihooks knowledge refresh                                # embed what changed now
```

`--ledger` defaults to `AGENTIHOOKS_SWARM`. Each hit carries its parents, nearest first, so a task hit names its phase and a comment hit names its task and phase.

`AGENTIHOOKS_KNOWLEDGE_EMBEDDER` chooses the embedder: `hash` (default) or `semantic`, which matches by meaning, so a question worded differently from a task still finds it. `semantic` calls an OpenAI-compatible embeddings endpoint named by `AGENTIHOOKS_KNOWLEDGE_EMBED_URL` (HTTPS, or HTTP on loopback), `AGENTIHOOKS_KNOWLEDGE_EMBED_MODEL`, `AGENTIHOOKS_KNOWLEDGE_EMBED_DIMENSION` and `AGENTIHOOKS_KNOWLEDGE_EMBED_TOKEN`, sending at most 32 texts per request and ranking by cosine. A provider outage exits 1 with the reason. Each embedder and model keeps its own index file, so switching rebuilds rather than mixing vectors.

---

## `agentihooks instructions`

Register new instructions, search their vectors or reindex one namespace through
the [instructions register engine](instruction-register-engine.md). Supply the
process's source factory and persist new authoritative text before registration.

```bash
agentihooks instructions register \
  --namespace rules \
  --source my_app.instructions:source \
  --ref rule-42 \
  --text "New procedure"

agentihooks instructions search \
  --namespace rules \
  --source my_app.instructions:source \
  --text "procedure" \
  --limit 10

agentihooks instructions reindex \
  --namespace rules \
  --source my_app.instructions:source
```

Each command prints JSON. Registration reports removed and pending references,
storage status and any failure reason. Gateway models and credentials come from
the instruction register environment settings; the vectors live in the swarm store.

---

## `agentihooks swarm <slug> expert`

`expert start <mission file> [--effort medium|high|xhigh]` names one hard task or
problem and opens a lineage atomically within `AGENTIHOOKS_EXPERT_AGENT_CAP`
(default two). `AGENTIHOOKS_EXPERT_EFFORT_MAX` is its default effort and ceiling
(default high). `max` is refused; stored higher efforts are clamped on launch,
resume and handover. `expert status` prints cap, places taken and effort limit
with each value's source; JSON returns `policy` beside the `lineages` list, including when that list is empty.

The occupying expert ends with `expert complete <proof file>` on accepted
mission proof or `expert cannot --note "<report>"` when it cannot go on. The
latter sends its report to the front door and frees its place. The lineage
takes no next mission. See [Expert lineage](expert-lineage.md).

## `agentihooks swarm <slug> culture`

Read and write a swarm's shared culture text.

```bash
agentihooks swarm my-swarm culture show                  # print the culture
agentihooks swarm my-swarm culture add "One instruction line"
agentihooks swarm my-swarm culture set culture.md        # replace it from a file
agentihooks swarm my-swarm culture remove 5              # drop line 5 as culture show prints it
agentihooks swarm my-swarm culture check                 # operator rules the culture and canon no longer hold
agentihooks swarm my-swarm culture check --bundle ~/dev/agentihooks-bundle
```

An instruction line has no end by time: only enforcements have a time to live. `set` and `add` date the lines they add or change with the day they were written and take no time to live; a line goes only by `remove` or by a `set` that leaves it out. `remove` refuses a heading or blank line.

`check` only reads. It loads the [operator rule register](operator-rules.md) from
the linked bundle, or the folder `--bundle` names, takes the rules the register
recorded from swarm culture or seat canon, and prints JSON: `swarm`, `checked`,
`present` (the ids the culture or a live canon note on any master seat still holds) and
`missing` (each other rule's `id`, `kind` and `words`). A missing rule is added
back by the master with `culture add` or a canon note. A rule retired on purpose, whose row names in `ended` why, is not checked; no rule ends by time. With no linked bundle or
no register the command fails and names what is missing.

---

## `agentihooks swarm <slug> set` for swarm lanes

Set the shares and the intent lines of a swarm's numbered lanes, and move work between them. The operator, a
master and the slave of the front door may do both, [nobody else](../pillars/swarm.md#who-sets-a-lane); see
[Swarm lanes](../pillars/swarm.md#swarm-lanes) for when to open one and
[Swarm lane settings](configuration.md#swarm-lane-settings) for the values.

```bash
agentihooks swarm my-swarm set lane-weights=60,20,20                    # shares of lanes 1, 2 and 3
agentihooks swarm my-swarm set "lane-2-intent=Repair the CI runners"    # what the lane is for
agentihooks swarm my-swarm set lane-2-intent=                           # clear it
agentihooks swarm my-swarm set class.expert.login=slot:3 class.expert.remote=on   # experts on a claude ai login
agentihooks swarm my-swarm classes                                      # what is set and what runs, per class
agentihooks api --slug my-swarm --as master@my-swarm phase set p-runners swarm_lane=2
agentihooks api --slug my-swarm --as master@my-swarm task set t42 swarm_lane=2
agentihooks api --slug my-swarm --as master@my-swarm phase add p-docs "Docs" --swarm-lane 3
agentihooks api --slug my-swarm --as master@my-swarm task add t43 "Fix the runner image" --lane eng --phase p-runners --swarm-lane 2
```

`agentihooks swarm my-swarm status` prints the weights and each intent. With `--json`, `swarm_lanes` holds the
unfinished tasks, the agents, the share and the intent of each lane.

---

## `agentihooks claude` / `agenti`

Launch Claude Code on one of the `AH_CC_TOKEN_<slug>` accounts, with
`--dangerously-skip-permissions` and every other flag passed through. See
[Claude Account Load Balancing](../pillars/load-balancing.md).

```bash
agenti                          # fewest live sessions among accounts below their band cap
agenti --route work             # force AH_CC_TOKEN_work, ignore the cap
agenti --model fable            # Fable models also weigh the separate Fable quota
agenti --route api              # force the api side; fails when no api endpoint is configured
agenti --route claude-ai        # a stored claude ai login, never a token
agenti --route claude-ai --slot 2   # only stored claude ai login slot 2, whatever quota it has left
```

`--route claude-ai` picks the hive's current stored claude ai login, else the
next numbered one with room, and prints
`[agenti] account=<name> route=claude-ai slot=<n>`; see
[Live sessions on a claude ai login](account-login.md#live-sessions-on-a-claude-ai-login).
Every Claude master launches this way, whatever route or slot it was given, and
keeps the current slot until 98% of its week is used.

`--route <slug>` of a swarm or hive worker is refused on the account of a live
master at 70% of the week left or less, with
`reserved master slot: workers stop at 70% of the week left`; see
[the worker line](../pillars/load-balancing.md#the-worker-line).

The launch line reports `account`, `routing_left` and `sessions=n/cap`, or
`account=api kind=api` for the api side. The api weight decides which side a
launch takes; with every account at its cap the launch falls back to the api.
When the api is full or absent too, the launch fails with `no Claude account has
a free session under its quota band`.

## `agentihooks codex`

Launch Codex on one of the `AH_CX_TOKEN_<slug>` accounts, with every other
argument passed through.

```bash
agentihooks codex                    # the account the router picks by quota
agentihooks codex --route work       # AH_CX_TOKEN_work
agentihooks codex --slot 2           # only the login saved in Codex slot 2, whatever quota it has left
agentihooks codex login --slot 2     # sign in to slot 2
agentihooks codex login --list       # account, plan, week left, end date and who uses each slot
agentihooks codex login --remove 2   # empty a free slot
```

`--slot` never reaches Codex, and `--slot` with `--route` refuses. See
[Codex login slots](account-login.md#codex-login-slots).

## `agentup`

A shell function in the block `agentihooks init` writes at the end of the shell
file, so it replaces an older function of the same name above it.

```bash
agentup                         # agentihooks claude --route claude-ai --slot 1
agentup --slot 2 -r             # Claude on claude ai login slot 2, resuming
agentup --codex                 # agentihooks codex --slot 1
agentup --codex --slot 2 -r     # agentihooks codex --slot 2 resume
agentup --help                  # both on one screen
```

`--codex` may stand anywhere before `--`. With it, `-r` and `--resume`, with or
without a conversation id, become `codex resume`. All other arguments pass
unchanged. A pane that restarts runs the line again as it was typed.

## `agentihooks balance`

Probe and rank every Claude account, plus the api row when an endpoint is
configured. Columns: `#`, `ACCOUNT`, `KIND` (`subscription`, `interactive`,
`api`; the Codex default login reads `interactive`, as routing offers it), `STATE`,
`SESSIONS` (live/cap), `WEIGHT` (api rows), `CAP`, `ROUTING LEFT` and the five
hour and weekly windows (`n/a` on an api row).

```bash
agentihooks balance                                  # probe (60 s cache) and rank
agentihooks balance --current                        # mark the account this session runs on
agentihooks balance --refresh                        # ignore the cache
agentihooks balance settings                         # every routing setting and the store in use
agentihooks balance set claude-api-weight=25         # live share of the api side, 0 to 100
agentihooks balance set codex-api-max-sessions=4     # api session cap; none clears it
```

`balance set KEY=VALUE ...` takes the keys `claude-api-weight`,
`codex-api-weight`, `claude-api-max-sessions`, `codex-api-max-sessions`,
`master-account-claude` (and `master-account-claude-2` to `-5` for the other login
slots), `master-account-codex`, `master-tier-claude` and `master-tier-codex`. It validates every pair before writing, prints
`store=redis` or `store=file <path>` and one `key: before -> after` line per key,
and exits 2 on an unknown key or an invalid value. See
[Claude Account Load Balancing](../pillars/load-balancing.md#routing-settings).

---

## `agentihooks init-agent`

Open a routed Claude session in a new terminal (WSL, macOS, native Linux).

```bash
agentihooks init-agent --dir ~/dev/repo --name fix-x --prompt-file task.md -- --model opus
agentihooks init-agent --handoff --dir "$PWD" --name repo-handoff --prompt-file handoff.md
```

| Flag | Meaning |
|---|---|
| `--dir`, `--name`, `--prompt` / `--prompt-file` | Directory, session/tab name, opening prompt |
| `--dry-run` | Print the launch without opening a terminal |
| `-- --effort E`, `AGENTIHOOKS_CLAUDE_EFFORT`, `AGENTIHOOKS_CODEX_EFFORT` | The launch effort (default `medium`). Nobody runs at `max`: an ordinary `max` request launches at `xhigh` and prints the refusal. An expert additionally obeys `AGENTIHOOKS_EXPERT_EFFORT_MAX`, high by default. |
| `--inbox-channel` | Claude: load the AgentiHooks [inbox channel](codex-inbox-transport.md#three-inbox-paths) and answer Claude's development channels warning in herdr. It first registers the `inbox` MCP server in the Claude config, also on `--dry-run`; see [Claude config lock](#claude-config-lock). A Claude launch in herdr loads the channel without the flag, so an inbox item reaches the session while it is idle; the flag asks for it on any other host. When herdr fails and the launch falls back to a native tab, the channel's warning waits there for the operator |
| `--codex-transport legacy\|app_server`, `--seat` | Select the transport and admitted seat for a managed Codex swarm launch; see [Managed Codex terminals](codex-managed-terminal.md) for configuration and viewer behavior |
| `--start-timeout` | Seconds to wait for the terminal to start (default 30) |
| `--route-timeout` | Seconds to wait for the new session's route report (default 150) |
| `--canary-timeout` | Seconds to wait for the new session to run its profile canary (default the rest of the launch deadline); see [Canary deadline](profile-launch-home.md#canary-deadline) |
| `--launch-until` | Epoch milliseconds by which the launch must return; bounds the launch deadline. A hive passes its start's expiry less an acknowledgement margin |
| `--defer-canary` | With `--profile`: return once the launcher starts, printing `route_status=pending`, `profile_validation=pending` and `profile_report=<path>`; a detached child finishes the route and canary waits and writes any failure into that report. The swarm tick passes it for Claude masters; see [Deferred master canary](profile-launch-home.md#deferred-master-canary) |
| `--handoff` | Quota handoff: any account but this one, no bare-Claude fallback, marks this session handed off once the new one is routed; exit 3 on failure |
| `--profile <name>` | Render this role profile once, record its home in the launch report and mount that home in the launched session; see [Profile launch home](profile-launch-home.md) |
| `--overlay <name>` | Overlay the profile wears; repeat for up to three |
| `--bundle-revision <commit>` | Render the profile only from this bundle commit. With a shared bundle linked the value has three parts, `<root commit>:<shared commit>:<user commit>` (`<root commit>:<shared commit>:` when no user bundle is linked); with only a user bundle linked it is `<root commit>:<user commit>`. The swarm records it at launch, with `-` as the shared field when the shared bundle has no commit to record (`<root commit>:-:<user commit>`). A value that omits the user bundle's commit, or has an empty shared field, is refused rather than rendering the mutable tree. A `-` field, and a host without the recorded shared bundle, warn and render without it; a two-part value recorded before the shared bundle was linked renders with the shared bundle's current commit, warns, and stamps that commit |

Output is `key=value` lines: `status=started`, `route_status` (`routed`, `bare`,
`failed`, `pending`), `account`, `placement`, and `handoff=done|failed` with
`--handoff`.

Folder trust: before a Claude launch, a folder Claude has not trusted (neither it
nor a parent has `hasTrustDialogAccepted` in `$CLAUDE_CONFIG_DIR/.claude.json`,
else `~/.claude.json`) is recorded as trusted, so the session never waits at the
trust question. The launcher pins the session to that same config home: it
exports the caller's `CLAUDE_CONFIG_DIR`, or unsets it when the caller has none,
so a herdr pane's own environment cannot point Claude at another file.
`trust=trusted|marked|untrusted` names the outcome;
`AGENTIHOOKS_TRUST_LAUNCH_DIR=0` turns marking off. On `untrusted` the launch
still goes ahead and stderr says the session waits for someone to answer.
Marking takes the Claude config lock; see [Claude config lock](#claude-config-lock).

Hosts: herdr when its binary is installed (on `PATH` or in `~/.local/bin`), else
the native terminal. `--host herdr|native` or `AGENTIHOOKS_TERMINAL_HOST` overrides.
In herdr the session opens as a tab in the caller's workspace, in `--workspace
<label>` (crew), or in the repository's workspace; `--placement split|workspace`
changes that. The output adds `workspace_id`, `tab_id`, `pane_id` and `agent_name`.

Agents: `--agent claude|codex`; without it, the harness of the account the session
rotation picks: the eligible Claude or Codex account with the fewest live sessions
under its band cap (see Load balancing). Codex runs directly (`route_status=direct`).

With `--profile`, the output adds `profile_validation=validated` and
`profile_binding=<json>` once the launched session has run its binding canary.
The launcher starts the session through `agentihooks select-profile NAME
--home=<recorded home>`, so a pull of `dev` or another code root between
prepare and launch does not change the home the session mounts.

### Claude config lock

Two launch steps write the Claude config file, `$CLAUDE_CONFIG_DIR/.claude.json`
(else `$CLAUDE_CODE_HOME_DIR/.claude.json`, else `~/.claude.json`): folder trust
marking and inbox channel registration. Each takes the lock Claude Code itself
uses for that file, a `.claude.json.lock` directory beside it, and removes the
lock when its write ends, so neither writes while a Claude session holds the file.

| Writer | Takes the lock when | Lock still held after 3 seconds |
|---|---|---|
| Folder trust marking | A Claude launch goes into a folder the config does not trust yet and marking is on (`AGENTIHOOKS_TRUST_LAUNCH_DIR` is not `0`, `false`, `no` or `off`) | `trust=untrusted`; stderr prints `agentihooks init-agent: Claude does not trust <dir> (<config>.lock is held); the session will wait at Claude's folder trust question until someone answers it in its pane`, and the launch goes ahead |
| Inbox channel registration | `init-agent --inbox-channel`, and `select-profile` when the Claude arguments carry `--dangerously-load-development-channels=server:inbox` | The launch fails with exit 2: `agentihooks init-agent: <config>.lock is held`, or `agentihooks select-profile: <config>.lock is held`, which also fails a pending launch report |

Registration takes the lock on every such launch and rewrites the file only when
the stored `inbox` entry under `mcpServers` differs from the current one.

Both writers treat a lock the same way. A lock directory whose modification time
is `claude_trust.STALE_LOCK_SECONDS` (10 seconds) old or older is abandoned, the
stale bound of Claude Code's lockfile: the writer removes it through
`claude_trust._reclaim` and takes the lock at once, with no wait. A younger lock
belongs to a live holder: the writer checks it again every 0.1 seconds, takes it
as soon as it is gone or reaches the bound, and gives up after 3 seconds. Reclaim
removes the directory with `rmdir`, so it removes only an empty one.

A rendered profile home is the Claude config home of every launch of that profile
on the host. A launch killed while it holds the lock leaves the empty directory
behind; reclaim lets the next launch remove it, where a plain wait would fail
every later Claude launch of the profile with `is held`.

#### Check a lock

The lock of the config this shell's launches use, and its age in seconds since
its modification time, which is what the stale bound reads:

```bash
lock="${CLAUDE_CONFIG_DIR:-${CLAUDE_CODE_HOME_DIR:-$HOME}}/.claude.json.lock"
test -d "$lock" && echo "age $(( $(date +%s) - $(stat -c %Y "$lock") ))s" || echo free
```

Every lock in the rendered profile homes on this host:

```bash
find ~/.agentihooks/profiles/.homes -name .claude.json.lock -type d -printf '%TY-%Tm-%Td %TH:%TM %p\n'
```

An empty lock 10 seconds old or older needs no action: the next launch that
writes the config removes it.

#### Claude config lock troubleshooting

- **`<config>.lock is held`.** The lock stayed younger than 10 seconds for the
  whole 3 second wait: another writer held it, such as a Claude session writing
  its config or another launch registering at the same moment. Launch again. A
  lock whose age resets between checks is being taken again by another writer;
  leave it in place. A lock directory with files inside also reads as
  held until it is 10 seconds old.
- **`[Errno 39] Directory not empty: '<lock>'`** (Linux). The lock is 10 seconds
  old or older and has files inside, so `rmdir` refuses it: registration fails
  with this error and trust marking reports `untrusted` with it. Look inside,
  check by hand that none of the Claude processes `pgrep` lists runs with that
  config home as its `CLAUDE_CONFIG_DIR`, then remove the lock if it is still
  10 seconds old or older:

  ```bash
  lock="${CLAUDE_CONFIG_DIR:-${CLAUDE_CODE_HOME_DIR:-$HOME}}/.claude.json.lock"
  ls -la "$lock"
  pgrep -a claude
  test -d "$lock" && [[ $(( $(date +%s) - $(stat -c %Y "$lock") )) -ge 10 ]] && rm -r "$lock"
  ```

- **`trust=untrusted` with `is held` and a launch that went ahead.** Only trust
  marking timed out; answer the trust question in the session's pane, or launch
  again once the lock is free.
- **`trust=untrusted` with `AGENTIHOOKS_TRUST_LAUNCH_DIR is off`.** Marking is
  turned off by `AGENTIHOOKS_TRUST_LAUNCH_DIR` set to `0`, `false`, `no` or `off`
  in any case, so the launch never takes the lock for trust.

#### Tests and guards

- Feature `inbox-channel-lock-reclaim` in `feature-map.json`.
  `tests/inbox/test_channel_server.py::test_registration_reclaims_an_abandoned_native_config_lock`
  registers the channel over a lock half an hour past the bound, removes the lock
  and never sleeps.
  `tests/inbox/test_channel_server.py::test_registration_leaves_a_lock_inside_the_stale_bound_to_its_holder`
  keeps a lock 5 seconds inside the bound, checks it through
  `claude_trust._reclaim` on every try and fails with `<lock> is held`.
- Feature `claude-trust-lock-reclaim` guards folder trust marking in
  `tests/test_claude_trust.py`: an abandoned lock from a killed launch is
  reclaimed and the folder marked, a live holder still blocks the mark, and the
  reclaim helper itself reclaims a lock exactly at the bound.
- Semgrep incident rule `mkdir-lock-without-reclaim`: a `while True` loop that
  takes a lock with `mkdir` and retries on `FileExistsError` without first calling
  a reclaim helper and continuing is an error. The Semgrep workflow runs every
  rule in `.semgrep-incidents/`. Run it by hand with:

```bash
semgrep scan --config .semgrep-incidents/mkdir-lock-without-reclaim.yml scripts/
semgrep --test --config .semgrep-incidents/mkdir-lock-without-reclaim.yml \
  .semgrep-incidents/mkdir-lock-without-reclaim.py
```

---

## `agentihooks select-profile`

Select a profile, model and effort for one run, mount its rendered home and
start `agentihooks claude` or `agentihooks codex`.

```bash
agentihooks select-profile engineer --agent claude -- --model opus
agentihooks select-profile engineer --home="$HOME/.agentihooks/profiles/.homes/engineer/<key>/claude" --agent claude --dry-run
```

| Flag | Meaning |
|---|---|
| `name` | Profile to select |
| `--agent claude\|codex\|copilot` | Harness (default `claude`); per-run profiles support `claude` and `codex` |
| `--model`, `--effort minimal\|low\|medium\|high\|xhigh` | Model and effort; otherwise the profile's `profile.yml` defaults, then the harness defaults. `max` is refused; a stored or inherited ordinary `max` runs at `xhigh`. Experts obey their environment ceiling, high by default. |
| `--overlay <name>` | Wear this overlay; repeat for up to three |
| `--bundle-revision <commit>` | Render only from this bundle commit; `<root commit>:<shared commit>:<user commit>` when a shared bundle is linked (`-` for a shared bundle with no commit), `<root commit>:<user commit>` when only a user bundle is |
| `--home <dir>` | Mount this rendered home instead of rendering; refused unless its binding matches the profile and harness and its persona and sources are unchanged |
| `--dry-run` | Print the selected environment and `argv=` line without starting the harness |

Arguments after `--` pass through to the harness. For Claude, when they carry
`--dangerously-load-development-channels=server:inbox`, the inbox channel is
registered in the mounted home's `.claude.json` before Claude starts, under the
[Claude config lock](#claude-config-lock). A refusal exits 2 with
`agentihooks select-profile: <reason>` and fails a pending launch report. Home
checks, refusals and troubleshooting: [Profile launch home](profile-launch-home.md).

---

## `agentihooks headless run`

Run one full rendered profile unattended on Claude Code or codex-cli and print
one JSON object with `status`, `output`, `session`, `exit_code`, `transcript`
and `run_dir`. Exits 0 only when `status` is `ok`.

```bash
agentihooks headless run engineer --input 'Reply with JSON whose answer is the word pong.'
agentihooks headless run engineer --input prompt.md --schema schema.json --harness codex --tier low --timeout 600 --out runs/codex
```

| Flag | Meaning |
|---|---|
| `PROFILE` | Profile to run |
| `--input TEXT\|FILE` | Prompt text, or a file holding it (required) |
| `--schema FILE` | JSON schema file the output must match |
| `--harness auto\|claude\|codex` | Harness (default `auto`: `AGENTIHOOKS_TARGET`, else `claude`) |
| `--out DIR` | Run folder (default `<AGENTIHOOKS_HOME>/headless/<UTC stamp>-<8 hex>`) |
| `--tier high\|low`, `--effort` | Model tier (default `high`) and effort (default `medium`) |
| `--timeout SECONDS` | Kill the run after this many seconds (default `1800`) |

Statuses, run folder, tiers, worker mode and troubleshooting:
[Headless profile runs](headless-run.md).

---

## `agentihooks workflow`

List, check and run workflows: YAML files of stages, each stage one or more
headless profile runs. `run`, `status` and `resume` print one JSON object, the
saved run state or `{"error": ...}`; `run` and `resume` exit 0 only when the
run ends `passed`.

```bash
agentihooks workflow list
agentihooks workflow validate ./review.yaml
agentihooks workflow run simple-workflow --case case.txt --run-id cleanup-dry-run --harness codex
agentihooks workflow status cleanup-dry-run
agentihooks workflow resume cleanup-dry-run
```

| Command | Meaning |
|---|---|
| `list` | Every loaded workflow with its layer and file |
| `show NAME` | One workflow with its defaults filled in |
| `validate FILE\|NAME` | Check a workflow file or a loaded name |
| `run NAME --case FILE [--run-id ID] [--harness auto\|claude\|codex]` | Start a run in `<AGENTIHOOKS_HOME>/workflows/runs/<ID>` (default id: 32 hex characters) |
| `status RUN` | Print the saved state; launches nothing |
| `resume RUN` | Continue from the saved stage with the saved definition and harness |

File format, layers, run folder, state fields, limitations and troubleshooting:
[Workflow runs](workflows.md).

---

## `agentihooks terminate-agent`

List live Claude Code and Codex sessions, end one by exact name, session UUID or
PID, or stand down one managed Codex conversation without ending its process.

```bash
agentihooks terminate-agent --list --type any        # TYPE NAME SESSION_ID PID PGID STATUS CWD
agentihooks terminate-agent eng@abc-0042 --dry-run   # resolve and validate, send nothing
agentihooks terminate-agent eng@abc-0042             # SIGTERM the process group, SIGKILL if it survives
agentihooks terminate-agent master@abc-0007 --now    # also while the operator talks to this master
agentihooks terminate-agent ci@abc-0815 --stand-down --dry-run
agentihooks terminate-agent ci@abc-0815 --stand-down --swarm <slug>
```

| Flag | Meaning |
|---|---|
| `--type claude\|codex\|any` | Limit listing and matching to one harness (default `any`) |
| `--list` | Print the live sessions table |
| `--dry-run` | Resolve and validate, print what would happen, change nothing; ends `result=validated signal=none` |
| `--force-shared` | Allow ending a process whose other session UUIDs would end with it |
| `--stand-down` | Stand down one managed Codex conversation instead of signalling a process |
| `--swarm <slug>` | Swarm whose Codex records the stand-down reads; without it, the swarm the agent name belongs to |
| `--term-timeout` | Seconds to wait after SIGTERM, and again after SIGKILL (default 3) |
| `--pane <pane>` | Match only the sessions that run in this pane of the caller's herdr server, whatever their name, session UUID or PID |
| `--keep-pane` | Leave the agent's herdr pane open after it exits |
| `--now` | End a master the operator typed to inside the last 300 seconds, or whose answer to him still runs. Without it the command refuses, prints that the master stays in its seat and exits 2, with `--dry-run` too. The ledger page's Terminate passes it |
| `--json` | Print the resolution report as one JSON object |

### Which processes the list shows

`--list`, and every selector match outside `--stand-down`, reads two sources:
the session registry and the local process table. `--stand-down` matches only
Codex records, through the stand-down resolver. A process counts as an agent
when the basename of its command name or of one of its first two arguments is
`claude` (or the argument ends in `claude-code/cli.js`), or is `codex` or starts
with `codex-`.

| Source | Shown when | `STATUS` |
|---|---|---|
| Registry record | Its status is `alive` or `handed_off`, its recorded PID is a live agent process, and it was recorded in this process namespace or carries no namespace stamp | The record's status |
| Process table only | An agent process that no shown record names, including one behind a record with any other status, such as `suspect`, or behind a record from another namespace | `unregistered` |

Left out of both:

- Zombie (`Z`) and dying (`X`) processes.
- Records stamped with another process namespace, such as a session inside a
  container on the same host: this process table cannot judge their PID. When
  the local namespace cannot be read, every stamped record counts as foreign.
- An unregistered `claude` process with `-p` or `--print` anywhere in its
  arguments. Print mode runs one prompt and exits; it holds no interactive
  session to end. A print mode process that does have a registry record still
  lists under that record.

```text
$ agentihooks terminate-agent --list --type claude
TYPE    NAME          SESSION_ID  PID   PGID  STATUS        CWD
claude  eng@abc-0042  3f2c...     4121  4121  alive         /home/me/dev/worktrees/repo/eng-abc-0042
claude  kept          -           4380  4380  unregistered  -
```

Two columns can show something other than the raw record:

- A Codex record whose working folder is a Codex memory thread shows the
  `SESSION_ID` and `CWD` of its process's main conversation, when the same PID
  has another `alive`, `handed_off` or `superseded` record outside a memory
  thread. Without one, the memory thread's own values stay.
- An unregistered process whose parent is also an agent process has an empty
  `NAME`, printed `-`, unless its command line carries `--name`. The `--name`
  value shows as given. Two cases show the process's
  `AGENTIHOOKS_AGENT_NAME` instead: the `--name` value equals that name with
  `@` written as `-`, or the variable is set and the `--name` value is a master
  pane title such as `master 2 · rig`.

The real output separates columns with tabs. A `claude -p "hello"` running
beside the two listed sessions adds no row. Rows sort by type, name,
session id and PID.

### Terminate a process

A termination validates the target first: the PID's start time, command and
arguments match its listing, its process group ID is above 1, every member
belongs to one POSIX session, and the group does not contain the caller. It then
sends SIGTERM to the whole process group, waits `--term-timeout`, rechecks the
target's identity and sends SIGKILL to any survivor. Output is the resolution
line (`action`, `type`, `name`, `session_id`, `pid`, `pgid`, `members`,
`pane_id` in herdr), then `result=terminated escalation=SIGKILL|none` and, in
herdr, `pane_id=<id> pane=closed|kept|close-failed (...)`. Exit 2 is a refused
resolution or validation; exit 1 is a failed signal or a process that outlived
SIGKILL.

One interactive Codex process can carry several conversations, each listed as
its own row with the same PID. Ending that process ends all of them, so a
termination refuses it with
`target process is shared by other session UUIDs: <ids>; use --force-shared`. Add `--force-shared` only when every listed
conversation belongs to the agent being stopped.

### Stand down one Codex conversation

`--stand-down` stops one conversation of a managed Codex agent, one the swarm
launched on the Codex app-server and recorded in its Codex transport records,
and sends no signal. The selector is matched against each record's agent name,
thread id, session id and execution id in the swarm. A stand-down:

1. Marks that execution's transport record `stood_down`. The agent's inbox pump
   treats the execution as no longer current and stops, so the conversation
   takes no new turns from the inbox.
2. Waits up to 10 seconds for an inbox publication to that seat already in
   flight to finish.
3. Reads the thread from the app-server and, when its last turn is in
   progress, interrupts that turn with `turn/interrupt`, then waits up to 10
   seconds for the turn to stop.

The app-server process and every other conversation it hosts keep running.
Under `--stand-down` only `--swarm` and `--dry-run` change the run; `--type`,
`--json`, `--force-shared` and `--keep-pane` are ignored, `--term-timeout` is
only checked to be positive, and `--list` prints the listing instead.

```text
$ agentihooks terminate-agent ci@abc-0815 --stand-down --dry-run
action=stand-down-dry-run
stops: conversation <thread> of ci@abc-0815 (execution <id> generation 3): its active turn (last recorded: <turn>) is interrupted and it takes no new turns
keeps: app-server pid 41872: not signalled
keeps: conversation <uuid> of eng@abc-0816: not interrupted
result=validated signal=none
```

The dry run reads the swarm's recorded transport state and the live process
list, and does not contact the app-server, so `last recorded:` is the turn the
inbox last submitted or reconciled, or `none`. Without `--dry-run` the same
`stops:` and `keeps:` lines print, the stand-down runs, and the command ends
`result=stood-down stood_down=<agent> thread=<thread> interrupted=<turn>`; the
run interrupts only a last turn the app-server reports in progress, and
`interrupted=` is empty when none was.

| Exit | Output | Meaning and next step |
|---|---|---|
| 0 | `result=validated signal=none` | Dry run; nothing changed |
| 0 | `result=stood-down ...` | Fenced and, when a turn ran, interrupted |
| 1 | `terminate-agent: <error>` then `<agent> stays fenced from new inbox turns; run the same stand down again to interrupt its turn` | The fence is written first, so the record is `stood_down` after this exit. Causes: an inbox publication still in flight, an unreachable app-server, or a turn still running after the interrupt. Rerun the same command. A Redis error or an unreadable transport record raises an uncaught traceback, also exit 1, with no `stays fenced` line; check the record's state before rerunning |
| 2 | `terminate-agent: refused: <reason>` then `terminate-agent: safe alternative: <alternative>` | Nothing changed; see the refusals below |

| Refusal reason | Safe alternative |
|---|---|
| No `--swarm` and the selector names no swarm agent | `pass --swarm <slug>` |
| The selector has no managed Codex conversation in the swarm, and it names one process | That process's PID and conversation ids, with `agentihooks terminate-agent <pid> --force-shared --dry-run`; the same command without `--dry-run` ends every conversation in the process, so run it only when all of them belong to this agent. An empty list means the process hosts no registered conversation: skip `--force-shared` and use the plain `agentihooks terminate-agent <pid> --dry-run` |
| The selector has no managed Codex conversation, and it names no single process | `agentihooks terminate-agent --list --type codex shows the live conversations` |
| The conversation already ended (`exited` or `failed`) | `nothing needs standing down` |
| The selector names several live conversations | `name one thread: <thread ids>` |

---

## `agentihooks herdr`

Install and configure herdr, the terminal host `init-agent` opens agents in.
herdr is enabled whenever its binary is installed, on `PATH` or in
`~/.local/bin`: every `agentihooks init` then (re)installs the herdr
integrations for Claude and Codex, and `init-agent` opens agents in herdr,
whatever `state.json` (`herdr.enabled`) says. When herdr is missing, the first
`agentihooks init` on a terminal asks once whether to install it and records the
answer; agents pass `agentihooks init --herdr yes|no`.

herdr's own agent resume stays on. After a herdr server restart every agent pane
reopens its conversation in the same pane.

- A pane started through the agentihooks router (`agentihooks claude`,
  `agentihooks codex`, `init-agent`) tells herdr at SessionStart to resume through
  the router: `agentihooks claude --route <account> --resume <id>` or
  `agentihooks codex --route <account> resume <id>`, keeping the pane's
  `CLAUDE_CONFIG_DIR` or `CODEX_HOME`. The pane comes back on its own account
  and profile; when that account is no longer configured, the router says so in
  the pane and starts nothing. A session the router sent to the API or to an
  interactive login names that login instead: `--route api` or
  `--route interactive`. When the endpoint or the login is gone, the router says
  so and starts nothing.
- A Claude pane on the `claude-ai` route reports the login slot it runs on:
  `agentihooks claude --route claude-ai --slot <n> --resume <id>`. A pane on the
  `master-login` route comes back as a shell with one line that says why and
  names the conversation: that login belongs to the masters.
- herdr takes the command once it has detected the agent, about a second after
  the start, and answers `resume_not_accepted` before that. The report is offered
  again every half second, at most 20 times.
- herdr takes a resume command from 0.9.2 on; the pinned release is 0.9.5. An
  older client answers `unknown option: --`, and an older server still running
  under a new client answers ok and keeps nothing. In both cases a pane outside a
  swarm and off the stored claude ai logins reports its session id instead, and
  herdr types its own `claude --resume <id>` or `codex resume <id>` into the
  restored shell: the conversation comes back on the default login. `agentihooks init` never restarts
  a running herdr server; `herdr status server` shows the version it runs.
- A pane whose launcher exported `AGENTIHOOKS_RESUME_LAUNCHER` (for example
  `smith claude ultra`, which sets up the gateway in the shell) reports that
  launcher with the resume arguments: `smith claude ultra --resume <id>` or
  `<launcher> resume <id>` for Codex. herdr types it into the restored shell, so
  the conversation comes back with the same login and model.
- A pane the router did not start, on an API key, Bedrock or a single default
  login, with no launcher reports nothing, and herdr runs its own
  `claude --resume <id>` or `codex resume <id>`.
- A swarm agent (`AGENTIHOOKS_SWARM`) reports a placeholder,
  `echo agentihooks swarm <slug> reopens <agent>`, so herdr brings its pane back
  as a shell and never resumes it on the default login. The swarm's reboot
  recovery then reopens the agent once, on an account with quota left, in that
  same pane when herdr shows it waiting at a bare shell with the agent's
  conversation, else in a new pane. A herdr before 0.9.2 keeps no placeholder;
  that is logged and no session id is reported in its place.
- With [pane restore](#agentihooks-pane) on, a session that a typed command
  started in a pane whose shell records its commands reports
  `agentihooks pane restore --agent <claude|codex> --conversation <id> --pane <address>`
  instead, also on a stored claude ai login. herdr types that command into the
  restored shell and the pane comes back through the line that was typed there.
  The address is the one the pane's journal is kept under, so the command still
  finds the journal after herdr gave a moved pane another address. A swarm
  agent, a named launcher and a pane a launcher started report what the points
  above say.

`AGENTIHOOKS_HERDR_RESUME=off` turns herdr's agent resume off entirely: configure
then writes `[session] resume_agents_on_restore = false`, and no pane reports a
resume command. Agents come back only through the swarm's reboot recovery.

Releases before this one forced `resume_agents_on_restore = false`. The first
configure after upgrading removes that key when it is the only one in
`[session]`, and records `herdr.resume_released` in `state.json` so it never
touches the key again. A `false` written by hand after that stays.

```bash
agentihooks herdr              # status; offers to install when herdr is missing
agentihooks herdr install      # official installer, then configure
agentihooks herdr configure    # herdr integration install claude|codex; agent resume kept on
```

## `agentihooks pane`

Pane restore brings back what a herdr pane was running after the herdr server
stopped, crashed or the machine restarted. It is on by default, from the first
shell a pane starts after `agentihooks init`. `AGENTIHOOKS_PANE_RESTORE=false`
in an agentihooks env file switches it off, and a pane picks that up when its
next shell starts.

The first interactive bash of a herdr pane keeps the pane's last typed command
in a private journal under `~/.agentihooks/herdr/pane-commands/`, one small file for each pane address of
each herdr server. The journal holds the command line, its folder, whether it
is still running and its exit status. A Claude or Codex session started in the
pane adds its conversation id at every session start. Only the agent the last
command of the pane started does, through shells or, on a terminal, through any
other program. A session another agent starts in the same pane, a one shot run
or a background session carries the pane's environment and leaves the journal
alone.

```bash
agentihooks pane last                     # the last command of this pane and what a restore would run
agentihooks pane last --pane w3:p2 --json
agentihooks pane restore                  # run it again in this pane
agentihooks pane restore --route spare    # bring an agent launch back on another account
agentihooks pane restore --dry-run        # print the command line, run nothing
agentihooks pane restore -- --effort high # add arguments before the conversation
agentihooks pane restore --command        # the last command, even when an agent launch came before it
```

What a restore runs:

- A command that started its agent through `agentihooks claude` or
  `agentihooks codex` runs again exactly as typed, whatever it is: an alias, a
  shell function, a script in any language, a chained line. The launcher writes
  into the journal that the last command of the pane started an agent, and when
  the restore runs that command again the launcher reads the conversation from
  the environment. It leaves out the prompt and an earlier `--resume`,
  `--continue`, `--session-id` or `resume` it was given and goes on with that
  conversation. `--route SLUG` replaces the route and the slot there, and
  arguments after `--` are added there.
- A command that starts `claude` or `codex` itself gets the conversation typed
  behind it: `--resume <id>` for Claude and `resume <id>` for Codex. In a line
  chained with `&&` or `;` that works when the harness comes last. A line that
  cannot take it runs as typed and starts a new session, and the restore names
  the conversation. The option shapes are read from `claude --help` or
  `codex --help`.
- For that second way a function or script has to hand its arguments on, the way
  `"$@"` does, and it keeps the arguments it was given, also a prompt. The first
  way needs nothing from it. Of a line that starts several agents, the first
  goes on with the conversation and the others start as written.
- A one shot run (`claude -p`) and a subcommand are no session; a restore says
  so and runs nothing.
- A conversation whose transcript file is gone cannot be resumed: its launch
  starts a new session on the same line, and the restore says so.
- Any other command runs again exactly as typed.
- A last command that was never recorded, because it was kept out of the shell
  history or a launcher started it, runs nothing; the restore says which.
- A restore by hand prefers the last agent launch of the pane when plain
  commands came after it; `--command` takes the last command instead.
  `--route` is refused for a pane that started no agent session.

After a herdr restart, the first prompt of each pane shell looks at the
journal. When the last command had started an agent it runs again, also when
that agent had ended. Any other command comes back when it was still running
and starts with an entry of `AGENTIHOOKS_PANE_RESTORE_AUTO`; one that was still
running and is not listed is named in one line with the way to run it again. A
one shot run and a subcommand of a harness are no agent session. The default
list is
`ssh,mosh,watch,tail,journalctl,htop,top,btop,k9s`. An entry may hold several
words, such as `kubectl logs`, `*` approves every command, and a line with
`&&`, a pipe or a redirect comes back by itself only under `*`.

Nothing comes back by itself in a pane that herdr did not bring back from its
saved session. herdr numbers panes from one again when it starts without that
session, so a new pane can get the address of an earlier one. The pane shell
therefore keeps a copy of the session file next to the server's socket while it
starts, seconds before herdr could write a new pane to it, and a restore runs
only when that copy names the pane. In any other case the command is named, and
`agentihooks pane restore` still runs it by hand.

Never recorded as a command: a line kept out of the shell history by a leading
space, `exit`, an `agentihooks pane` command, and the launcher line agentihooks
types for `init-agent`, a swarm or a quick swarm. Those panes keep the recovery
they had; pane restore never reruns them. Nothing runs when text was already
typed into the pane before its first prompt, which is how herdr's own resume
and this one stay out of each other's way.

Limits:

- bash 5 or newer only. A shell started inside a pane shell records nothing.
- In a pane shell `ignoredups` leaves `HISTCONTROL` and `ignoreboth` becomes
  `ignorespace`, so a repeated line can be told from a hidden one. The shell
  removes the repeated history entry itself at the next prompt. `erasedups`
  stays; under it a line typed again within the same second as its last entry
  is recorded as hidden.
- The journal holds command lines as typed, like the shell history does, also
  a password typed on a line. Of the arguments a function or script hands to
  the launcher it keeps option names only, no value. Its files are readable by their owner only, and
  a line that starts with a space stays out of it.
- A pane moved to another workspace gets a new address from herdr. Its agent
  session still comes back, because the command reported to herdr names the old
  address. Any other command of a moved pane comes back by hand:
  `agentihooks pane restore --pane <old address>`.
- Programs come back at 24 by 80 until a client attaches to herdr, then resize.
- With a socket set by hand through `HERDR_SOCKET_PATH`, herdr keeps its session
  file somewhere else. Commands are then named after a restart, not rerun.

## `agentihooks quota`

Quota left for every agent harness: one row per Claude account (router cache, or a
live probe with `--refresh`) and one for Codex, read from the newest rate-limit
event in Codex's session logs.

```bash
agentihooks quota            # AGENT ACCOUNT KIND STATE SESSIONS WEIGHT CAP 5H LEFT 5H RESET 7D LEFT 7D RESET SOURCE
agentihooks quota --json
```

## `agentihooks quick`

Start and run a [quick swarm](../pillars/swarm.md#quick-swarm) in the current herdr tab.

```bash
agentihooks quick up [--agents 4] [--harness claude|codex|program|list] [--auth routed|default|api|named:reference|list] [--command JSON] [--engineer-command N=JSON] [--names a,b,c] [--master-name NAME] [--dir PATH]
agentihooks quick status                  # one JSON line per seat, with its current session and the commands that bring it back
agentihooks quick send <seat> "<text>"    # post to another seat through the room
agentihooks quick room                    # the room lines sent to this seat since it last read
agentihooks quick root-cron               # the exact call of the master's Session Root Cron and the reminders added to it
agentihooks quick root-cron add "<reminder>"   # add a reminder that follows every firing; kept in the quick folder
agentihooks quick root-cron remove <number>    # take a reminder away
agentihooks quick root-cron --durable     # for a master on a harness with no session cron: add it as the durable cron of its seat
agentihooks quick handoff [<doc>]         # check that the successor can start, accept this seat's Handoff v2; it starts in this pane
agentihooks quick relaunch <seat> --folder <quick folder>   # start a pending seat's successor
agentihooks quick relaunch <seat> --folder <quick folder> --force   # start the seat again, the master included, ending an agent that still runs in its pane
agentihooks quick relaunch <seat> --name <name> [--folder <quick folder>]   # end the seat's session and start it again under this name, kept at every later start
agentihooks quick relaunch <seat> --folder <quick folder> --keep-trying   # try again for about 15 minutes, each reason printed in the pane
agentihooks quick relaunch <seat> --folder <quick folder> --adopt   # seat this live session and its pane as the seat's occupant
agentihooks quick tick                    # one quick tick round, as the hourly safety nudge round runs it
agentihooks quick tick --checks           # the masters' time limits, due task completion rounds and the replacement of a silent crew member, as cron runs it every five minutes
agentihooks quick review [--folder <quick folder>]   # one task completion round now; posts what is not finished to the master
agentihooks quick stop [--now]            # remove the room, each seat's place in it and the registry; seat folders stay; refused while the operator talks to the master, unless --now
```

Authentication applies to native engineers; the calling session remains master
with its current login. Omitted `--auth` keeps automatic routed selection,
unless the master itself runs unrouted on an inherited API token with no
account registered to route to, in which case it picks `api` by itself.
`--auth default` uses each harness's ordinary local login, `--auth api` starts
the plain harness on the caller's inherited `ANTHROPIC_*` environment with no
account routing and no native login probe, and `--auth named:reference`
selects an existing account suffix or token environment variable name.
Default, api and named modes bypass automatic quota tiers and account
switching. A missing or incompatible reference is refused before panes are
created. Pass names, never credential values.

An agent started with `--auth api` gets the `ANTHROPIC_*` endpoint, token or
API key, custom headers and model names of the process that starts it, so they
need to stand only in the master's own shell. They pass through a file only
its owner can read, which the launcher removes before the harness starts; a
failed launch removes it too. A pane whose shell has its own endpoint and
credential keeps them. The automatic retry round holds no such values: it
starts an api seat only when the pane's shell has them. Otherwise
`quick status` shows `api_start`, the command to run in the master's pane.

One choice applies to every engineer. A comma separated list must contain one
choice per engineer, in pane order. For example:

```bash
agentihooks quick up \
  --agents 3 \
  --harness claude,codex \
  --auth default
agentihooks quick up \
  --agents 3 \
  --harness claude,codex \
  --auth named:claude_account,named:codex_account
```

Status exposes the saved `auth` mode and safe `account` reference. Handoff,
forced relaunch and automatic retry retain that selection. Native sign in and
session binding checks still apply; an unavailable login leaves the seat pending.

Use `--command` for a common literal JSON argv and repeat `--engineer-command`
for overrides. Engineer numbers start at one; they exclude the master. The
executable is resolved from `--dir` and the caller's `PATH` before any pane is
created. Arguments containing spaces, `$HOME` or shell operators stay literal.
No shell is added. Put credentials in the program's environment or use an
existing named native authentication reference.

```bash
agentihooks quick up \
  --agents 4 \
  --harness claude,codex,program \
  --auth default \
  --command '["/opt/local/native-wrapper"]' \
  --engineer-command '2=["/opt/local/codex-wrapper","--preset","two words"]' \
  --engineer-command '3=["/usr/bin/tail","-f","/opt/local/events.log"]'
```

Claude and Codex wrappers receive their saved argv prefix followed by the native
CLI arguments generated by the launcher, including the opening prompt. They
also receive `AGENTIHOOKS_QUICK_PROMPT_FILE`, the three quick identity variables,
the selected native authentication and the native profile environment. A wrapper
must forward those arguments and that environment to its declared native CLI;
its native session must bind before the seat is ready.

A `program` engineer requires a command. It receives its argv, directory and
quick identity, and becomes ready on its recorded process identity. Native
agent hooks, automatic conversational handoff and prompt typing are unavailable.
Room messages remain stored. Status and master context expose the executable
name and lifecycle capabilities without argument values. Initial launch,
manual or forced relaunch and automatic retry reuse the saved recipe.

## `agentihooks seat brief`, `seat notes`, `seat handoff`, `seat recap`, `seat show`

`seat brief` prints the seat this session holds, read only, in this order: the
seat's handoff, the swarm culture, the latest recap, canon notes and its own newest notes,
then a footer. A swarm seat reads the swarm Redis seat store (shared canon and the
seat's own notes, data figures and corrected notes withheld); a quick seat reads its
seat folder and the quick swarm's culture file, with the recap taken from the
handoff's Done, Stopped at and Next sections.

The culture, the handoff and every canon note print whole every time, whatever
their size; nothing is cut to fit. A latest recap whose sections the present
handoff carries prints `Held whole in the handoff above.`; any other recap prints
whole. Only the seat's own plain notes (note and insight) page: the newest that fit
the room `AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES` (default 16000 bytes, counting the final
newline) leaves after the whole parts, newest first; when the whole parts alone
pass the budget every plain note goes to `seat notes`. Data notes are only counted. A swarm seat's notes each carry their age in whole days since their
stored `at` and a mark to check before acting when that age is past 14 days. A
master seat's brief opens with its newest checkpoint whole; older checkpoints follow
newest first while they fit a third of the budget, and a line names `agentihooks
seat checkpoints --limit <n>` for those left out; `seat notes` pages exactly the
notes the footer counts. The footer reads `<n> notes omitted; read them
with agentihooks seat notes.`

`seat notes [--page N]` prints exactly the own and data notes the brief left
out, a page at a time within the same budget; each page ends with `Page N of M` and
the command for the next one. A note larger than a page prints alone on its page;
only that page passes the budget. `seat handoff` and `seat recap` print those parts
whole. A session with no seat prints one line saying so and exits 0. If the swarm store is unavailable,
`seat brief` reports the outage, prints the error to stderr and exits 1. The first read guard stays blocked.
Run the brief again when the store recovers to read the notes.
A missing page, a file read error or a store failure in the other seat commands still exits 1.

```bash
agentihooks seat brief
agentihooks seat notes --page 2
agentihooks seat handoff
agentihooks seat show
```

`seat show` prints only the seat address the session's agent record holds in its
swarm, such as `slave@<slug>`, and an empty line for a session with no seat. It reads
no culture, notes or traces, so a script that must act from one seat can call it on
every run; a store failure prints the error and exits 1.

A master seat's brief and opening prompt also print, under the `Checkpoints:` line and
outside the byte budget, everything the operator typed in that pane in the last 24
hours, whole and newest first, each pasted block cut to one line. The open time limits
stand above those words.

`seat limits` prints the time limits the operator typed in the master pane that are
still open, each with its id, its deadline, how long it has left or how late it is, which
expert is on it since when, and
his words. Code reads a limit from his typed words and keeps it at once, as one file
beside the checkpoints. `next`, `you have`, `I gave` and `hurry` always set one. A bare `in 8
hours` sets one too, unless the words before it say how a thing behaves (`it goes to the
archive in 8 hours`) and none near it orders work. Past the deadline the
master's guard refuses a builder until an expert was started. An expert whose mission or
prompt quotes his words or names the limit's id is on the limit from its start, before the
deadline too, and `expert stop` takes it off. The swarm comes from the
session, or from `--slug`. The master of a quick swarm has the same command: its limits
stay in the quick folder, the quick tick tells it at half the time and at the deadline,
in one message when a short limit ended between two checks, and `--slug`
takes that folder. In a repository without `dev` its limits close on the default branch.

```bash
agentihooks seat limits
agentihooks seat limits close <id> --commit <sha> --seen "<one line on what was seen live>"
agentihooks seat limits drop <id> "<reason>"
agentihooks seat limits hold "<words>" --slug <slug>
```

`close` is refused unless the commit is on `origin/dev` of the folder it runs in, was made
after the limit was set, and the line is given. `drop` ends a wrong catch and keeps the reason. `hold` keeps a limit that
is due at once on the given words. No command moves a deadline: only words the operator
types set one.

## `agentihooks progress-data`

`progress-data <slug>` prints the ledger collections the progress email links
(tasks, freezes, plans, phases, followups and alerts) as one JSON object. The
progress email skill's collect step runs it, so it reads the ledger through the
agentihooks command and its own interpreter with no path setup.

```bash
agentihooks progress-data rig-grade-swarm
```

## `agentihooks progress-email`

The settings, last send with its sender, and send lock of the operator's progress email are one
record per repository in the swarm store, alike on every computer. The progress email
skill and the late email alarm read and write it through this command's record.

```bash
agentihooks progress-email read agentihooks
agentihooks progress-email due agentihooks
```

| Action | What it does |
|---|---|
| `read` | Prints the settings and the send history as JSON, without the recipient's address unless `--address` is given |
| `due` | Prints `yes` when the next email is due, else `no`. The due time is one cadence after the check that sent the last email, the last check at or before that send |
| `lock` | Takes the send lock and prints `locked`. It exits 1 with `refused` while the email is not due or another send of the last 15 minutes holds the lock |
| `renew` | Holds the caller's own lock another 15 minutes, right before the send. It exits 1 with `refused` once another caller took the lock over; then nothing may be sent |
| `unlock` | Ends the caller's own send lock |
| `settings` | Merges the settings given as JSON on standard input |
| `sent` | Records a sent email now with the seat and agent that sent it, takes `left` and `commits` as JSON on standard input, and ends the lock. A session without a seat is kept by its name alone |
| `logins` | Prints one line on the master logins of every computer: how many are good, were signed in again by themselves since the last send and are stopped at a page only a person passes, with the command for each stopped one |
| `save-doc` | Saves the Google doc given as JSON on standard input as the repository's only copy, with the time and who saved it. It prints `saved`, never the doc, and exits 1 with `refused` when it was given no document |
| `doc` | Prints the copy as JSON with `saved_at`, `by` and `document`, or `null` while there is none |
| `review-save` | Saves the fact review from standard input for the rendered `--mail` and its `--report` |
| `review` | Prints the stored fact review |

Before a review save, the tool hook records the reading session, helper identity and
the rendered mail and report digests. This record expires after two minutes and is
consumed once. A helper can review its parent's mail when the harness supplies its
agent identity; the writing session still cannot review its own mail. Another seat
and its helper remain independent reviewers. A caller-provided name or receipt
reference cannot create helper proof. Claude carries the hook-issued reference in
the rewritten command; Codex binds the record to the harness's child thread.
Where a harness omits helper identity, the existing independent-seat rule applies.
Use a direct command with literal file paths and optional standard-input redirection;
command mentions, substitutions and compound shell commands issue no proof.
The fresh-session check `progress-email-reading-session` exercises this bridge in
an isolated store and sends no email.

Called by a swarm agent, `due`, `lock` and `renew` answer only the master seat that
[acts as front door](../pillars/swarm.md) and its slave seat: `master@<swarm>` and
`slave@<swarm>` while no stand in is open. Every other agent gets `no` or `refused`, so a
sender that lost the duties during its work does not send. `sent` still records a mail that
left as the duties moved.

Only a master holds the Google sign in, so a master saves the copy and the sender, on any
computer, builds the email from it. See
[Overdue progress email](../pillars/swarm.md#overdue-progress-email).

A computer that still holds the folder `~/.swarm-progress-notification-email/<repo>/`
brings its values into the record at its first command, while there is no record.

## `agentihooks duty-state`

What the resource check and the task completion check of a swarm's master seat keep between
rounds is in the swarm store, alike on every computer. See
[Task completion check](../pillars/swarm.md#task-completion-check).

```bash
agentihooks duty-state read rig-grade-swarm list
echo "the lab doc" | agentihooks duty-state append rig-grade-swarm list
agentihooks duty-state claim rig-grade-swarm "resource check"
```

| Action | What it does |
|---|---|
| `read` | Prints `list`, `report`, `log` or `readings` |
| `write` | Replaces the `report` with standard input |
| `append` | Adds standard input to the `log` or the `readings` under its time, agent and computer, and keeps their newest 128 KiB; adds to the `list` the lines it does not hold yet |
| `remove` | Takes the lines on standard input out of the `list` |
| `claim` | Takes a name for 30 minutes and prints `claimed`. It exits 1 with `refused` while another agent or computer holds it. Its holder claims it again to keep it longer |
| `release` | Ends the caller's own claim |

It exits 2 when nothing was read or saved, so a state that cannot be read never looks like an empty one.
A computer that still holds the files `completion/list.md`, `completion/report.md`, `completion/log.md` and
`master/resource-check.log` in `~/.agentihooks/swarm/<id>/` brings each over at its first command, while the store has
none of it. An empty file counts as none.

## `agentihooks classify`, `classifier stats`, `classifier eval`

Ask the LiteLLM decision models typed questions, and read the decision log. `stats` also counts the
starts that took their rule because the gateway gave no answer. Details in
[Decision classifier](classifier.md).

```bash
agentihooks classify --state state.json --questions questions.json [--purpose P]
agentihooks classifier stats [--purpose P]
agentihooks classifier eval NAME [--live N]
```

## `agentihooks balance`

```bash
agentihooks balance              # every account: state, SESSIONS n/cap, routing left, resets
agentihooks balance --current    # which account this session runs on
agentihooks balance --refresh    # ignore the 60-second quota cache
agentihooks balance --fable      # include the Fable weekly quota
```

`SESSIONS` counts live interactive Claude processes per account from `/proc`;
sessions on no account are listed under the table as `unrouted`.

---

## `agentihooks gc`, `lease`, `scratch`

Workspace lifecycle for agent-created directories: git worktrees, scratch dirs and tool files.

```bash
agentihooks gc                     # report what is safe to remove
agentihooks gc --enforce           # act on findings that are due: remove, snapshot to wip/, archive
agentihooks gc --json              # full report; also written to ~/.agentihooks/gc-last.json
agentihooks gc --path ~/scratchpad/myrepo
agentihooks gc --landed REPO --branch NAME   # say whether dev holds the work of a published branch; --enforce removes it from GitHub
agentihooks gc --install-timer     # hourly agentihooks scheduler cron (agentihooks install does this when LIFECYCLE_GC_ENABLED)
agentihooks gc --remove-timer
agentihooks lease <worktree>       # record the calling agent session as owner (wt.sh new calls this)
agentihooks lease <dir> --kind scratch|ephemeral
agentihooks scratch new                 # mkdir ~/scratchpad/<repo>/<task> + lease, prints the path; the name is built
                                        # from the session (<swarm>-<task> or its session base), another name is refused
agentihooks name worktree|tmp [--check NAME]  # the built worktree name wt.sh uses: the session base, then -2, -3
agentihooks host-guard install|check     # link and schedule the host process guard, or report its drift;
                                        # see host-process-guard.md
agentihooks scratch rm <task-dir>       # safe replacement for rm -rf "$dir": refuses when another
                                        # process works inside, another live session holds the lease,
                                        # or a nested worktree has uncommitted or unpushed work
```

A path is actionable only when it is **unused** and **removing it loses nothing**:

- Unused: no live process has its cwd inside it, no lease holder is alive (pid + `/proc` start time + `boot_id`, or a live session file with the same `sessionId` and matching `procStart`), nothing in it changed recently (except a clean pushed worktree whose lease holders are all gone), and the machine has been up at least 2 h. A worktree untouched `WT_STALE_DAYS` days skips the process, git lock, git operation and uptime checks; only the primary checkout, a protected branch and a live lease holder keep it.
- Worktrees: clean and reachable from a remote after 2 h idle (`remove`), or at once when its lease names holders and none is alive; dirty or unpushed after 24 h idle (`snapshot` — pushed to `wip/` first; in a scratch repository the snapshot is also kept as a local `wip/` branch and a failed push still removes the worktree); any worktree untouched `WT_STALE_DAYS` days (7, a non-numeric or non-positive value counts as 7), whatever holds it except a protected branch or a live owner. Primary checkouts and `dev`/`main`/`master` are never touched; git-locked worktrees and a merge/rebase in progress are kept until they go stale.
- Published branches: when the sweep removes a worktree, and when `wt.sh done` does, the branch it published on GitHub goes too once `dev` holds the patch of each of its commits, under whatever hash the landing gave them. It stays when it holds other work or a merge commit, is the head or base of an open pull request, is protected, the default branch, a merge queue or a plant branch, when another worktree is on it or follows it, when it moved after it was judged, and when GitHub does not name the open pull requests.
- Scratch task dirs (`~/scratchpad/<repo>/<task>`): idle past the root's `idle_days`, then the oldest dead dirs while the root is over `budget_gb`. A `.keep` file pins a dir; files at depth ≤ 2 are never touched.
- Injection traces (`~/.agentihooks/injections/<session>.jsonl`): removed once the session is no longer live and the trace was last written more than `AGENTIHOOKS_TRACE_KEEP_DAYS` ago (default: the root's `idle_days`, 14). Liveness is checked again right before removal.
- An action is `due` only after two sweeps at least 1 h apart in the same boot, except removal of a clean pushed worktree whose owner left, which is due on first sight. `--enforce` re-checks each due path against a fresh process snapshot right before acting.
- `snapshot` builds a commit from the worktree through a temporary index (ignored files and files over 50 MB are left out and listed), with `[skip ci]` in the message, and pushes it to `wip/<repo>/<worktree>-<timestamp>`. A failed push keeps the worktree, except in a scratch repository, where the snapshot stays on a local `wip/` branch and the worktree is removed.
- Removals are journaled in `~/.agentihooks/gc-journal.json`; the next sweep finishes any removal a crash interrupted.
- Herdr panes: `init-agent` (every swarm, resume and proof launch) and `run-in-terminal` with a command record each pane they open in `~/.agentihooks/herdr/panes/` (pane id, terminal id, tab, workspace, owner swarm and session, launch time, route status). `gc` lists, and `gc --enforce` and every `swarm tick` close, a recorded pane whose agent is gone: it sits at a bare shell (the agent or command exited, or the launch failed), its swarm agent was retired, or its swarm stopped or was removed. Never inside `AGENTIHOOKS_HERDR_GC_GRACE_MINUTES` (default 5) of launch, while its input line holds text, or while its screen changed or its agent was prompted inside `AGENTIHOOKS_INBOX_QUIET_S`; a pane whose terminal id changed, or a swarm store that cannot be read, keeps the pane. A pane agentihooks never recorded, such as a plain `run-in-terminal` shell, is never touched. A tab or workspace the sweep empties is closed. Each close prints with its reason, `herdr: closed pane …` in the tick journal (`TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-1h" --until now`). The tick judges only panes a swarm opened; `gc` judges every recorded pane. Decision order, idle clock and log lines: [Idle swarm pane sweep](../pillars/swarm.md#idle-swarm-pane-sweep).
- Codex execution homes (`$XDG_RUNTIME_DIR/cx` and `~/.agentihooks/cx`): a home no live process owns, by working folder, argument, open file or an answering server socket, and unchanged for ten minutes is listed under `codex_homes` in the JSON report and removed by `--enforce` on first sight, after its rollouts are appended to the canonical Codex home. Removals are logged to `~/.agentihooks/gc-codex-homes.jsonl`. See [Reclaim orphan execution homes](codex-managed-terminal.md#reclaim-orphan-execution-homes).
- Claude ai login folders (`~/.agentihooks/claude-ai/<name>/`): the folder of an ended session, and a `copy-<time>` set aside beside a live one, is listed under `login_folders` in the JSON report once no live process runs on it or names it and nothing in it changed for ten minutes. `--enforce` removes it on first sight, after its conversations are in the main Claude folder; the newer file wins, and a folder whose conversation is longer than the newer one there is kept and reported as an error. Removals are logged to `~/.agentihooks/gc-login-folders.jsonl`.
- Launch run folder (`$XDG_RUNTIME_DIR/agentihooks-claude-terminal`): launch scripts, route reports, prompts, start markers and profile reports older than a day are removed, and closing markers whose launcher has exited.

Triggers: an `agentihooks-gc` cron on the agentihooks scheduler (`0 * * * *`) starts `gc --enforce` at the top of every hour; install and upgrade remove the older `agentihooks-gc.timer` systemd unit. Every PreToolUse call that names a path inside a managed worktree or scratch task dir records the session as a lease holder; while gc is removing that path the call is blocked with a retry message. When free space on the `$HOME` disk drops below `AGENTIHOOKS_DISK_WARN_GB`, tool calls get a warning (at most every 10 min) and a sweep starts at once. SessionStart and SessionEnd start a sweep at most every `AGENTIHOOKS_GC_INTERVAL_MIN`, as a detached hook task.

Roots come from `profiles/_base/lifecycle.json`, overlaid by `lifecycle.json` in the bundle, each active profile and `~/.agentihooks/lifecycle.json`, merged by `id` (`"enabled": false` drops a root). Kinds: `worktrees`, `scratch`, `ttl` (delete idle entries), `archive` (gzip idle files matching `include`), `traces` (delete injection traces of ended sessions).

### Git maintenance and object counts

Lifecycle setup registers the primary checkout behind each discovered managed
linked worktree for native Git maintenance. Registration uses the global Git
`maintenance.repo` entries, so several worktrees of one repository produce one
primary checkout entry. A repository with no discovered managed linked worktree
is outside this discovery path.

```bash
agentihooks gc --install-timer
```

This installs the hourly lifecycle sweep and checks maintenance registration on
every setup run. `agentihooks init` also runs this setup when
`LIFECYCLE_GC_ENABLED=true` (the default). Missing registrations use
`git maintenance start` in the operating system user's real home, which asks Git
to schedule its native maintenance. With a redirected `HOME`, setup uses
`git maintenance register` without starting the user's scheduler. Already
registered repositories are left registered without another start attempt;
registration alone does not prove the native Git scheduler is healthy.

A successful new registration prints, for example:

```text
[OK] git maintenance registered for /home/me/dev/myrepo
```

Subsequent setup runs print no maintenance line for that repository while its
registration remains present. Every `agentihooks gc --enforce` sweep also repairs
missing registrations immediately, without waiting for the cleanup confirmation
period. It can perform the other due cleanup actions described above too.
`agentihooks gc` without `--enforce` only reports registration and object counts.

#### Configure discovery

The existing lifecycle roots determine which linked worktrees are discovered.
For example, this personal `~/.agentihooks/lifecycle.json` adds a second worktree
root alongside the default `~/dev/worktrees`:

```json
{
  "roots": [
    {"id": "extra-worktrees", "path": "~/projects/worktrees", "kind": "worktrees"}
  ]
}
```

Place linked worktrees under `<root>/<repo>/<worktree>` (or
`<root>/<repo>/_tmp/<worktree>`). Nested linked worktrees in configured `scratch`
roots are also discovered. See [`lifecycle.json`](#lifecyclejson) for overlay
precedence and root settings. There is no separate maintenance root list or
backlog threshold setting.

#### Read a checkout's backlog

```bash
agentihooks gc
agentihooks gc --json | jq '.git_maintenance'
git config --global --get-all maintenance.repo
git -C ~/dev/myrepo count-objects -v
```

The `git` lines show the number of loose objects (`count` from
`git count-objects -v`) and pack files (`packs`), rather than sizes or the number
of packed objects. Example report-only output with a missing registration:

```text
git       78532 loose    47 packs  /home/me/dev/myrepo  (maintenance not registered)
```

The corresponding entry in the JSON report and `~/.agentihooks/gc-last.json` is:

```json
{
  "path": "/home/me/dev/myrepo",
  "registered": false,
  "outcome": "",
  "loose": 78532,
  "packs": 47
}
```

`registered` reflects membership in `maintenance.repo`, including a successful
registration during this sweep. `outcome` is empty when no registration was
attempted, `registered` when the attempt succeeded, or `failed: <reason>` when it
failed. Text output uses that outcome, or `maintenance registered` /
`maintenance not registered` when it is empty.

Counts are sampled on every completed sweep that reaches maintenance reporting;
registration does not run compaction synchronously or guarantee an immediate
reduction. Compare counts over time to spot a growing backlog before Git warns.
The sweep reports counts without raising a threshold alert. A scoped sweep with
`--path` includes a maintenance entry only if the **primary checkout** lies
within that scope. Scoping to its separate linked worktree directory can omit it;
use an unscoped sweep to see all discovered primaries.

#### Troubleshooting

A registration failure prints `[!!] git maintenance failed: <reason> for <path>`
during setup, or `failed: <reason>` in the sweep entry. Check Git's reported
scheduler or permission error, correct that cause, then repeat setup or an
enforcing sweep. Git execution errors and timeouts are reported per checkout so
other checkout entries can still be collected.

If object counting fails, JSON counts are `null` and text counts are `None`;
these mean unavailable, not zero. Run `git -C <primary> count-objects -v` to see
Git's diagnostic. If an entry is absent, check configured roots, the presence of
a managed linked worktree and any `--path` filter. If a registered checkout keeps
accumulating objects, inspect the native Git maintenance scheduler separately:
setup repairs a missing registration, but does not restart an already registered
repository's schedule or clear previous Git garbage collection errors.

### Worktree verdicts

Each worktree gets the first verdict that applies, checked top to bottom. The reason is the text `gc` prints in parentheses after the path.

A worktree untouched for `WT_STALE_DAYS` days (default 7) loses every `keep` and `skip` below except the primary checkout, a protected branch and a live lease holder: it is removed, pushed to `wip/` first when it holds uncommitted or unpushed work, with the reason `untouched over <days> days though <the hold it overrode>`.

| Condition | Action | Reason | Due |
|---|---|---|---|
| The repository's primary checkout | `keep` | `primary checkout` | never |
| On `dev`, `main` or `master` | `keep` | `protected branch <name>` | never |
| Locked by `git worktree lock` and no lease | `keep` | `git-locked` | never |
| A merge, rebase, cherry-pick, revert, bisect or index lock in the worktree's git dir | `skip` | `git <marker> in progress`, the marker file such as `MERGE_HEAD` | never |
| A live process has its cwd inside | `keep` | `a process works inside` | never |
| A lease holder is alive | `keep` | `owner session alive` | never |
| The machine has been up under 2 h | `keep` | `boot grace` | never |
| Throwaway lease (`--kind ephemeral`, `wt.sh tmp`), idle 2 h, even with uncommitted or unpushed work | `remove` | `throwaway checkout, owner gone` | after confirmation |
| Throwaway lease, idle under 2 h | `keep` | `throwaway, recent` | never |
| Clean, head on a remote, lease names holders and none is alive | `remove` | `clean and on a remote, owner left` | on first sight |
| Clean, head on a remote, no lease or a lease with no holders, idle 2 h | `remove` | `clean and on a remote` | after confirmation |
| Clean, head on a remote, no holders, idle under 2 h | `keep` | `clean, recent` | never |
| Uncommitted changes or a head on no remote, idle 24 h | `snapshot` | `unique work, owner gone: push to wip/ then remove` | after confirmation |
| Uncommitted changes or a head on no remote, idle under 24 h | `keep` | `unique work, recent` | never |

A `snapshot` of a worktree whose primary checkout sits inside the same scratch root adds `; scratch repository: removed if the push fails` to its reason: the snapshot is first kept as a local `wip/` branch in that primary checkout, and when the push fails the worktree is still removed, so a test fixture with an unreachable origin cannot hold its scratch folder forever. The local branch stays after a successful push too, and it lives only as long as the scratch folder that holds the repository.

Clean means `git status --porcelain` lists nothing, untracked files included. Head on a remote means `git rev-list HEAD --not --remotes` is empty, so a branch pushed under any name counts. Idle time runs from the newest of the worktree's index, `HEAD`, reflog and changed files. After confirmation means the action is `due` once two sweeps in the same boot, at least 1 h apart, gave it the same action; any `gc` run, report-only included, counts as a sweep. In the report, the second column is `due` when `--enforce` acts on the line and `pending` while it waits for that confirmation.

The owner left verdict ignores idle time and confirmation. `wt.sh new` and `agentihooks lease <worktree>` record the calling agent session as a holder when one is found among the parent processes, and every tool call that names a path inside the worktree adds its session. Once each of those sessions has ended, a clean pushed worktree goes at the next `gc --enforce`, usually within the hour. The process, live holder and boot grace checks above still come first, and `--enforce` repeats them against a fresh process snapshot before it removes anything. A worktree nobody leased becomes due once it has been idle 2 h and two sweeps at least 1 h apart have seen it so, and the verdict never applies to unpushed or uncommitted work.

When the repository is at the `WT_MAX_PER_REPO` cap (60) or free space on the worktree filesystem is below `WT_MIN_FREE_GB` (50), `wt.sh new` and `wt.sh tmp` first run `agentihooks gc --make-room <repo> --root <worktree root> --min-free-gb <floor> --max-per-repo <cap>`. It evicts the oldest worktrees under the worktree root not held by the primary checkout, a protected branch, a git operation, a process inside or a live lease holder, and untouched for at least a minute so a worktree another `wt.sh new` just created is never taken: clean pushed ones are removed, unique work is pushed to `wip/` and then removed, and one whose push fails is kept. The cap evicts only that repository's worktrees; the floor evicts from every repository under the root. The cap counts every worktree git lists for the repository, so one created outside the root by hand still counts and is never evicted. `wt.sh` refuses only when nothing safe is left, and prints `worktree eviction failed (exit N)` first when the eviction run itself fails. To free a repository by hand:

```bash
agentihooks gc --path ~/dev/worktrees/agentihooks          # report; owner left removals print as due
agentihooks gc --enforce --path ~/dev/worktrees/agentihooks
```

```text
remove    due         0.02 GB  /home/me/dev/worktrees/agentihooks/engineer-0007  (clean and on a remote, owner left)
remove    pending     0.02 GB  /home/me/dev/worktrees/agentihooks/notes  (clean and on a remote)
```

`engineer-0007` is removed by this sweep. `notes` has no lease holder, so it waits for a second sweep an hour later. A worktree still listed as `keep` with `owner session alive` belongs to a running agent: finish that agent's work and run `wt.sh done <name>` from it.

### Lease holders and resumed agents

A worktree lease is `agentihooks-lease.json` in the worktree's git admin directory (`git rev-parse --absolute-git-dir` from inside the worktree); a scratch task dir keeps `.lease.json` at its top. The lease lists up to 8 holders, each the agent process that claimed it:

| Field | Value |
|---|---|
| `session_id` | The hook payload's session id: the Claude session or the Codex conversation |
| `pid` | The nearest parent of the hook process that is `claude` or `codex`, searched at most 32 levels up |
| `start_time` | That process's start time in clock ticks, field 22 of its `/proc` stat file |
| `boot_id` | The kernel boot id when the holder was recorded |

`gc` counts a holder alive when its `pid` runs with the same `start_time` in the same boot, or when a Claude session file in `~/.claude/sessions` names the same `sessionId` with a live `pid` and matching `procStart`. Codex writes no such file, so a Codex holder is alive only while its recorded process runs.

On every PreToolUse call the lifecycle guard collects candidate paths from the tool input: `file_path`, `notebook_path`, `path`, `workdir`, and every token in `command` that starts with `/` or `~`. For each managed worktree or scratch task dir those paths fall in, it records the calling agent process as a holder unless that session already has a holder whose process still runs. Holders are keyed by session id, so a new process under the same session replaces the old entry instead of adding one.

This keeps a resumed agent's worktree leased. When an agent exits and resumes the same conversation in a new process (a Codex pane restart, a recovered seat), the lease still names the old `pid`, which is gone. The resumed agent's first tool call that touches the worktree replaces that holder with its live process. A Codex `Bash` call reaches the guard with its folder in `tool_input.workdir`, which `normalize_payload` copies from the rollout when the payload lacks it (see [Codex compatibility](CODEX-COMPAT.md)), so a Codex agent re-claims its worktree even when its commands name no path.

Before pull request #4915 the claim skipped any session already listed in the lease, live or not, and did not read `workdir`. On 19 October a Codex engineer resumed after its pane exited; its lease still held only the process `wt.sh new` recorded, and the hourly sweep removed its clean, pushed worktree as `clean and on a remote, owner left` while its draft pull request waited on checks.

Read a worktree's lease and check each holder against `/proc`:

```bash
cd ~/dev/worktrees/agentihooks/engineer-0007
python3 -m json.tool "$(git rev-parse --absolute-git-dir)/agentihooks-lease.json"
PID=628154                                   # a holder's pid from the lease
awk '{print $22}' "/proc/$PID/stat"          # must equal that holder's start_time
cat /proc/sys/kernel/random/boot_id          # must equal its boot_id
```

```json
{
    "kind": "worktree",
    "created_at": 1792742140.8260634,
    "holders": [
        {
            "session_id": "b0d53d40-38e3-4e82-bca1-1cb83a0d85a0",
            "pid": 628154,
            "start_time": 5683458,
            "boot_id": "64f5efa7-8967-4733-916b-9fcd69669c00"
        }
    ]
}
```

When `awk` prints `5683458` and the boot ids match, the holder is alive: `agentihooks gc --json --path <worktree>` carries the worktree in `findings` with action `keep` and reason `owner session alive`, or `a process works inside` when a shell sits in it, since that check comes first (the text report prints no line for a `keep`). A missing stat file or another start time means that holder is dead; a worktree whose holders are all dead is removed at the next sweep once it is clean and pushed.

Troubleshooting:

- **A running agent's worktree was removed as `clean and on a remote, owner left`.** Its lease named no live process at the sweep. An agent that resumed and since only waited (a checks wait, an idle pane) made no tool call naming the worktree, so its old holder stayed dead. Any tool call with a path or `workdir` inside the worktree re-claims it; `agentihooks lease <worktree>` run from the agent's shell records it directly.
- **The lease holds a dead `pid` for a live session.** The agent has not run a tool call inside the worktree since it resumed. Its next such call replaces the entry.
- **A tool call records no holder.** The hook found no `claude` or `codex` process among its parents, the path lies outside every `worktrees` and `scratch` root, or the worktree has no `.git` file pointing to an admin directory. A relative `workdir` never matches a root. `lifecycle pre-tool failed` in the hook log means the claim raised and the call went through unrecorded.
- **Finding what removed a worktree.** `~/.agentihooks/gc-last.json` holds every finding of the latest `gc` run with its outcome; the next run overwrites it. `~/.agentihooks/gc-journal.json` lists only removals still in progress. A worktree gone with no finding in the run after it last existed was removed by something else, such as `wt.sh done` from another session.

### `lifecycle.json`

Every layer is a JSON object with a `roots` list. Each root entry takes:

| Field | Default | Meaning |
|---|---|---|
| `id` | required | Merge key across layers; an entry without a non-empty `id` is ignored |
| `path` | required in the merged entry | Directory the root covers; `~` is expanded |
| `kind` | required in the merged entry | One of the kinds above; any other value drops the root |
| `idle_days` | `7` | Idle age before an entry is acted on |
| `budget_gb` | `0` | `scratch` only: size above which the oldest dead dirs go |
| `include` | `[]` | `ttl` and `archive`: list of file name globs the root acts on; empty means every entry. Dot names and the `archive` folder are always skipped |
| `enabled` | `true` | `false` drops the root after the merge |

Later layers update an earlier entry with the same `id` field by field, so an overlay names only what it changes. A personal `~/.agentihooks/lifecycle.json` that shortens the scratchpad idle time, turns off ledger archiving and adds a root of its own:

```json
{
  "roots": [
    {"id": "scratchpad", "idle_days": 3},
    {"id": "ledgers", "enabled": false},
    {"id": "build-cache", "path": "~/.cache/mybuild", "kind": "ttl", "idle_days": 2}
  ]
}
```

Each finding in `agentihooks gc --json` carries the `id` of the root it came from in its `root` field.

A layer the reader cannot open or parse contributes no roots and the other layers still load: a missing file, a path that is a directory or cannot be read, text that is not JSON, JSON whose top level is not an object (`null`, `[]`) and an object with no `roots` all count as empty. Inside `roots`, entries that are not objects or have no `id` are skipped. Nothing reports a skipped layer or entry, so a broken overlay leaves the other layers' roots in force without a warning.

Field types are not checked. These shapes raise out of the reader, which stops `agentihooks gc` with the error; on PreToolUse the lifecycle guard logs `lifecycle pre-tool failed` and lets the call through without recording a lease or blocking a path gc is removing:

- A file that is not valid UTF-8.
- `roots` set to `null` or a number; it must be a list.
- `path` set to a number, or `kind` set to a list or object.
- `include` set to `null`. `include` must be a list of strings: a bare string such as `"*.json"` is read as one pattern per character.

`idle_days` and `budget_gb` must be numbers: a string loads without error, and the sweep can fail later when it computes an entry's age limit or the scratch size budget from it.

---

## `agentihooks doctrine reload`

Re-render every installed profile home from the bundle checkout and tell every running Claude Code session once, on its next `UserPromptSubmit`, which documents changed. No session needs a restart.

```bash
agentihooks doctrine reload [--profile <name>] [--dry-run] [--clear]
```

`agentihooks init` re-renders only the profile homes of its own install target. It refuses to run in a rendered profile home or with `AGENTIHOOKS_SWARM` or `AGENTIHOOKS_PROFILE` set. `doctrine reload` runs there and re-renders the homes of every harness, so a manifesto or rule merged into the bundle reaches every rendered profile and its running sessions with no operator step.

### How it works

1. Reads the installed rules: `~/.claude/CLAUDE.md` and every `~/.claude/rules/*.md`. In a rendered profile home (`CLAUDE_CONFIG_DIR`) it re-renders the profile first; that home has no `rules/` folder, its `CLAUDE.md` carries persona and rules together. A home with [disclosure on](progressive-disclosure.md#compiled-homes) keeps its path rules in `rules/` instead. In `~/.claude` it first copies the bundle rule files recorded at install into `~/.claude/rules`.
2. Takes a snapshot of currently-alive session IDs from the broadcast registry.
3. Deletes `~/.agentihooks/mcp-catalog`, a folder no current version writes.
4. Writes `~/.agentihooks/force_refresh/rules-<profile>.json` containing the payload + pending session list. For a home that keeps [its doctrine on demand](progressive-disclosure.md) the payload is a notice of at most 2,000 characters: the ids changed, added and removed, each with its `doctrine://` address, and a count of those that do not fit. It compares the new home with every older home of the profile still kept for a running session, so a session that missed a reload hears that change too. For any other home the payload is its whole rules.
5. Re-renders every other installed profile home for each harness, `claude`, `codex` and `copilot`, from the bundle as the checkout holds it now, and prints `[OK] Re-rendered the <key> profile home` for each. It skips only the Claude home of the refreshed profile, the one `--profile` names or the one detected. Run without `--profile` from a rendered home, that is the home step 1 already rendered. Codex and Copilot homes get no marker; their sessions load the new rules at their next start.
6. Writes a refresh marker for every re-rendered Claude home, `rules-<key>.json` with that home's own payload, and prints `[OK] Refresh marker written for profile '<key>' (<n> sessions).`
7. Asks the running MCP server to read the changed homes at once. No server is no failure.
8. On each targeted session's next `UserPromptSubmit`, the hook checks that the session runs from the profile home the marker names, injects the notice, or the whole rules of a home without doctrine on demand, and removes the session from pending. A session of another profile is removed from pending with nothing injected.
9. When pending drains → marker deleted. Otherwise marker auto-GCs after 24h.

Sessions started AFTER the push never see the marker — they get fresh rules at `SessionStart`, so re-injection would be redundant.

A rendered Claude home lives at `~/.agentihooks/profiles/.homes/<key>/<render>/claude`, and `~/.agentihooks/profiles/.homes/<key>/current` points at the newest render. Each re-render moves `current`; a session started earlier keeps running from its older render folder. A swarm launch renders with the swarm's brain, so its newest home has a link of its own beside it, `current@swarm-brain`: a swarm start and an install leave each other's home as it is, a refresh renews each with the brain it was made with, and its sessions are told from that home under the name `<key>@swarm-brain`. On a host that starts only swarm seats, both links point at the same home. When it consumes the marker, the notice names `current`, and a home without doctrine on demand has its rules read from there, so the session receives the merged doctrine.

The render reads the bundle checkout linked with `agentihooks init --bundle <path>` as it stands, so pull the merged commit into that checkout first. In a Doctor swarm, `agentihooks doctor <slug> intervene refresh-rules`, where `<slug>` is the watched ledger or its Doctor ledger, runs this command and logs `The Doctor refreshed the installed rules for every running session.` on both ledgers.

### Flags

| Flag | Description |
|------|-------------|
| `--profile <name>` | Profile name (default: the profile of the rendered home it runs from, else detected from the `~/.claude/CLAUDE.md` symlink target, else `anton`) |
| `--dry-run` | Print what would be pushed (profile, content hash, payload size, target session IDs) without writing the marker or re-rendering any home |
| `--clear` | Delete any existing pending marker for the profile (cancel a push in progress) |

### Examples

```bash
# Preview which sessions would be hit
agentihooks doctrine reload --dry-run

# Tell all alive sessions what changed
agentihooks doctrine reload

# Cancel a pending marker without waiting for TTL
agentihooks doctrine reload --clear

# After a bundle merge: pull it into the linked bundle checkout, then reload
git -C ~/dev/agentihooks-bundle pull --ff-only origin dev
agentihooks doctrine reload

# The same refresh as a Doctor intervention on the watched swarm
agentihooks doctor my-swarm intervene refresh-rules
```

### The old name

`agentihooks refresh-rules` prints the new command and runs it with the same flags and exit codes.

### Troubleshooting

- A profile whose render is refused keeps its previous home, and the command prints `[--] Profile home <key> kept as it was: <reason>`. Fix the reason and run the command again. Any other render error stops the command; homes after that profile are not re-rendered and get no marker.
- `--profile` naming a profile other than the home it runs from skips that profile's Claude home without re-rendering it. Run the command without `--profile`, or from that profile's home.
- A session running from a legacy home, a real directory outside `.homes`, receives the refresh only when the command runs from that same home.

---

## `agentihooks mcp`

Two unrelated jobs behind one word: a surface-area report, and the agentihooks
daemon's lifecycle.

```bash
agentihooks mcp report [--project PATH]   # tool/token surface across every configured server
agentihooks mcp status                    # daemon: configured vs. actually running
agentihooks mcp start
agentihooks mcp restart
agentihooks mcp stop
agentihooks mcp probe                     # load the running daemon and read its memory
agentihooks mcp export                    # print the server's entry for another MCP client
agentihooks mcp config --format cursor    # the same entry in one client's own form
agentihooks mcp tags                      # print the tags this session holds
```

### The daemon subcommands

They drive the one server every session of this machine connects to; see
[MCP Transport]({{ site.baseurl }}/hooks/mcp-transport/).

`agentihooks init` starts the daemon itself, so `start` is only needed after a
reboot on a machine with no systemd user session, where the fallback backend has
no supervisor behind it.

### `probe`

`probe` sends 1,000 `tools/list` requests to the running daemon over 10 connections, then 1,000 over 30, and prints per
level the failed requests, the median and slowest answer and the resident memory. It exits 1 when a request went
unanswered, when the server holds more than 256 MB, or when its memory cannot be read, as on a machine without `/proc`.
A fresh server held 108 MB after both levels on 25 December 2026.

### `export`

`agentihooks init` registers the server in Claude Code, Codex and Copilot. `export` prints the same entry for any other
MCP client on this machine and writes nothing:

```json
{
  "mcpServers": {
    "agentihooks": {
      "type": "http",
      "url": "http://localhost:8642/mcp",
      "headers": {
        "x-agentihooks-target": "other"
      }
    }
  }
}
```

The address follows the server's own settings. Put the entry in the client's configuration file. Cursor, Windsurf and a
FastMCP client take it as it stands; VS Code's `mcp.json` wants `servers` in place of `mcpServers`. Claude Desktop, Cursor,
Gemini CLI and Goose have their own form in [`config`](#config).

The entry holds no token, because the server asks for none: whoever reaches its address can call every tool, so keep
`MCP_HOST` on loopback, its default. The entry names no session, so a tool or resource that depends on
the caller asks for an argument, such as `home` on a `doctrine://` read. A client that always works for one profile can send
its rendered home in the header `x-agentihooks-claude-config-dir`, `x-agentihooks-codex-home` for a Codex home or
`x-agentihooks-copilot-home` for a Copilot home.
[Caller identity](../hooks/mcp-transport.md#caller-identity) lists what the server reads.

### `config`

`agentihooks mcp config --format mcp-json|claude-desktop|cursor|gemini-cli|goose` prints that entry in the form one client
reads and writes nothing. `mcp-json`, the default, is what `export` prints.
[MCP server registration](mcp-server.md) says where each entry goes and what it leaves out.

### `tags`

`tags` prints the tags the calling session holds, one a line: `role:<name>`, `connector:<name>` for each connector of its
home, `swarm` inside a swarm, and `master`, `ci` or `doctor` where its lane, role or swarm is one. The shared server shows a component that carries such a tag only to the sessions that
hold it; see [Limits and visibility](../mcp-tools/index.md#limits-and-visibility).

### `status` and its exit codes

`status` is the one worth knowing. It prints the configured transport and
endpoint, what `~/.claude.json` declares, which supervisor is in play, whether
the process is up, whether the port answers, and names every mismatch between
them.

| Exit | Meaning |
|------|---------|
| `0` | running, and matching config |
| `1` | stopped |
| `2` | running, but diverged from config |

The divergence case is why this exists. A daemon started before a config change
keeps serving the old transport or port while `~/.claude.json` names the new one,
and nothing else reports it — the only symptom is tools that quietly fail to
appear.

### Supervisors

| Backend | Chosen when | Survives reboot |
|---------|-------------|-----------------|
| `systemd` | `systemctl --user` reaches a user bus | yes |
| `pidfile` | everything else — WSL2 without `systemd=true`, containers, macOS | no |

`AGENTIHOOKS_MCP_SUPERVISOR=systemd\|pidfile` forces one. An unrecognised value
warns on stderr and falls back to detection.

The pidfile backend records `~/.agentihooks/mcp-daemon.pid` and logs to
`~/.agentihooks/logs/mcp-daemon.log`, rolled to `.log.1` past 5 MB.

---

## `agentihooks uninstall`

Remove everything agentihooks installed from the system.

```bash
agentihooks uninstall [--yes]
```

### What gets removed

- `~/.claude/settings.json` -- if managed by agentihooks (detected via `_managedBy` marker)
- Skill copies in `~/.claude/skills` and `~/.agents/skills` -- those `managed_skills` in `state.json` records; a copy changed since is kept under `~/.agentihooks/set-aside/`
- Agents, commands, and rules in `~/.claude/` -- if they target the agentihooks repo
- `~/.claude/CLAUDE.md` -- if it points into `profiles/`
- MCP servers in `~/.claude.json` -- from profile `.mcp.json` files and `state.json`
- The agentihooks daemon -- stopped under both backends, and its systemd unit removed. Uninstall verifies afterwards and warns if a process survived, since an orphaned daemon with the CLI gone has nothing left to manage it
- Bashrc block -- the `agentienv` function and `agenti` alias are removed from `~/.bashrc`
- `agentihooks` CLI -- via `uv tool uninstall agentihooks`

### What is NOT removed

`~/.agentihooks/` (user data: logs, memory, state.json) is left in place. To fully reset:

```bash
rm -rf ~/.agentihooks
```

### Flags

| Flag | Description |
|------|-------------|
| `--yes` | Skip confirmation prompt (for scripting) |

---

## `agentihooks claude`

Launch Claude Code with `--dangerously-skip-permissions` and pass through any extra args.

```bash
agentihooks claude [extra-args...]
```

**Alias:** `agenti` (installed by `agentihooks init` in the bashrc block)

### How it works

The launcher injects exactly one flag: `--dangerously-skip-permissions`. Any extra arguments are appended verbatim. Model, effort, and other Claude Code defaults come from `~/.claude/settings.json` (rendered from each profile's `settings.overrides.json`).

> The `claude:` block in `profile.yml` was removed 2026-05-07; profile-level
> CLI flag mapping no longer exists.

### Examples

```bash
# Launch
agentihooks claude

# Use the alias
agenti

# Pass extra args to claude
agenti --model haiku --verbose
```

---

## `agentihooks ignore`

Create a `.claudeignore` in the current working directory (or a given path). Claude Code uses `.claudeignore` to exclude files from reading and indexing -- keeping credentials, build artefacts, and binaries out of the context window.

```bash
agentihooks ignore [path] [--force]
```

### What it creates

A `.claudeignore` covering:

| Section | Examples |
|---------|---------|
| Credentials & secrets | `.env`, `.env.*`, `*.pem`, `*.key`, `secrets/` |
| Build artefacts | `__pycache__/`, `dist/`, `node_modules/`, `target/`, `*.egg-info/` |
| Runtime data | `*.log`, `*.sqlite`, `*.db`, `*.lock` |
| Test output | `.coverage`, `htmlcov/`, `junit*.xml` |
| IDE / OS noise | `.idea/`, `.vscode/`, `.DS_Store`, `Thumbs.db` |
| Large binaries / media | archives, images, video, fonts |
| Virtual environments | `.venv/`, `venv/`, `env/` |
| IaC state | `.terraform/`, `*.tfstate`, `.terraform.lock.hcl` |

`.env.example` is explicitly un-ignored (`!.env.example`) so the template remains visible.

### Flags

| Flag | Description |
|------|-------------|
| `path` | Target directory (default: current directory) |
| `--force` | Overwrite an existing `.claudeignore` |

### Examples

```bash
# Create in current directory
agentihooks ignore

# Create in a specific project
agentihooks ignore ~/dev/my-project

# Overwrite an existing file with a fresh template
agentihooks ignore --force
```

---

## `agentihooks --list-profiles`

Print all available profiles and exit. Shows profiles from both the agentihooks repo and any linked bundle.

```bash
agentihooks --list-profiles
```

---

## `agentihooks bundle`

Manage the linked bundle directory.

```bash
agentihooks bundle <action> [path] [--rebase] [--shared | --user]
```

### Subcommands

| Subcommand | Description |
|------------|-------------|
| `link <path>` | Link a bundle directory. Stores the path in `state.json`. |
| `unlink` | Unlink the current bundle. |
| `list` | Show the linked bundle path, linked date, layer directory, and available profiles. |
| `pull` | Run `git pull` on the linked bundle directory. |
| `pull --rebase` | Run `git pull --rebase` on the linked bundle directory. |
| `layer` | Print the directory the linked bundle ships its content from: the `layer` its `bundle.yml` names, else the bundle root ([Bundle manifest](../bundles.md#bundle-manifest)). |

### Slots

| Flag | Slot | State key | Environment fallback |
|------|------|-----------|----------------------|
| none | root bundle | `bundle` | `AGENTIHOOKS_BUNDLE_PATH` |
| `--shared` | shared bundle, between the root and the user bundle | `shared_bundle` | `AGENTIHOOKS_SHARED_BUNDLE_PATH` |
| `--user` | personal user bundle, after the shared bundle | `user_bundle` | `AGENTIHOOKS_USER_BUNDLE_PATH` |

`--shared` and `--user` are mutually exclusive, and one directory fills one slot. Each flag applies to `link`, `unlink`, `list`, `pull` and `layer`. Unlinking the shared bundle removes the links it generated and keeps every bundle file. `init --force` keeps all three links. Content is later-wins in the order root, shared, user; profile names are first-wins in the same order.

### Examples

```bash
# Link a bundle
agentihooks bundle link ~/dev/my-tools

# Update bundle from remote
agentihooks bundle pull

# Update with rebase
agentihooks bundle pull --rebase

# Show bundle info
agentihooks bundle list

# Unlink
agentihooks bundle unlink
```

---

## `agentihooks link-profile`

Link an external directory as a chain-able profile. Where `bundle link` registers a *collection* of profiles, `link-profile` registers a *single* profile dir at any path on disk and (by default) appends it to the active chain.

```bash
agentihooks link-profile link <path> [--name <alias>] [--no-append] [--no-init]
agentihooks link-profile unlink <name> [--no-init]
agentihooks link-profile list
```

With `--solo` the same commands work in one repo or agent folder and leave the global install alone; see [solo links](#solo-links-one-profile-for-one-folder).

### Subcommands

| Subcommand | Description |
|------------|-------------|
| `link <path>` | Register `<path>` as a linked profile. Default behavior: append the basename to the active global chain and re-run `agentihooks init` so settings, CLAUDE.md, rules, and MCP all reflect the new chain. |
| `unlink <name>` | Remove the linked profile from the registry, strip it from the active chain, sweep any symlinks pointing into it, and re-install. |
| `list` | Show all linked profiles, their paths, the link date, and which are currently in the chain. Flags missing paths as `[MISSING]`. |

### Flags

| Flag | Effect |
|------|--------|
| `--name <alias>` | Use `<alias>` instead of the directory basename. Required if the basename collides with a built-in or bundle profile (link will refuse otherwise). |
| `--no-append` | Register the path in `state.linked_profiles` but do not modify the active chain. |
| `--no-init` | Update state but skip the immediate re-install. Operator runs `agentihooks init` later. |

### Examples

```bash
# Link an external profile dir → chain becomes anton,brain → install reapplied
agentihooks link-profile link ~/dev/brain-profile

# Link with explicit alias (avoids collision with built-in)
agentihooks link-profile link ~/dev/anton-fork --name anton2

# Register without touching the chain or running install
agentihooks link-profile link ~/dev/brain --no-append --no-init

# Show all linked profiles
agentihooks link-profile list

# Remove from chain and clean up symlinks
agentihooks link-profile unlink brain-profile
```

### State

Linked profiles live in `state.json` under a `linked_profiles` array:

```json
"linked_profiles": [
  {"name": "brain", "path": "/abs/path/brain", "linked_at": "<iso>"}
]
```

`_resolve_profile_dir` consults this array as the third lookup tier (after built-in and bundle), so `agentihooks init --profile anton,brain` works as soon as `brain` is registered.

### Stale paths

If a linked profile's directory is later deleted from disk, `agentihooks init` will WARN-skip it and continue with the surviving chain members. The hint message names the exact unlink command:

```
[WARN] Linked profile 'brain' path is missing — run 'agentihooks link-profile unlink brain' to clean up. Skipping.
```

### Solo links: one profile for one folder

A solo link brings a profile to the agents that start in one folder and to no other agent. It works for Claude Code and Codex, writes nothing into a harness home, and changes neither the global chain nor `state.json`. It is made once, by the command; no session start repeats it. Agent sessions may run it.

```bash
agentihooks link-profile link <path-or-name> --solo [--into DIR] [--target claude|codex] [--name <alias>] [--force]
agentihooks link-profile unlink <name> --solo [--into DIR]
agentihooks link-profile list --solo [--into DIR]
agentihooks init --here [--force]
```

| Command | Effect |
|---|---|
| `link --solo` | Adds the profile to `.agentihooks/config.yaml` of the folder and links it. Without `--into` the folder is the current one. |
| `unlink --solo` | Takes the profile out of the config and removes what its link made. |
| `list --solo` | Shows each file of each solo link and marks one that is missing, outdated or changed by hand. |
| `init --here` | Applies the config of the current folder and of every folder below it, in parallel. Folders whose name starts with a dot, `node_modules`, `venv` and `__pycache__` are skipped. |

Only the named profile comes, never the profiles it extends:

| In the profile | In the folder | Kind |
|---|---|---|
| `.claude/skills/<name>/` | `.claude/skills/<name>` | link |
| `.claude/agents/*.md`, `.claude/commands/*.md` | the same place | link |
| `.claude/rules/*.md` | the same place | written file |
| `CLAUDE.md` | `.claude/rules/<profile>.md` | written file |
| `.claude/skills/<name>/`, `.codex/skills/<name>/` | `.agents/skills/<name>`, for Codex | link |
| `.claude/settings.overrides.json`, hooks included | `.claude/settings.local.json` | added |
| `.claude/.mcp.json` | `.mcp.json`, approved by name in `enabledMcpjsonServers` | added |
| `CLAUDE.md` (or `.codex/AGENTS.md`) and `.claude/rules/*.md` | `developer_instructions` in `.codex/config.toml`, for Codex | added |
| `.claude/agents/*.md` | `.codex/agents/*.toml`, for Codex | written file |
| `.codex/config.overrides.toml` and the tool servers | `.codex/config.toml`, for Codex | added |
| the status line of the agentihooks base settings, never one of the profile | `tui.status_line` in `.codex/config.toml`, for Codex | replaced; an unlink gives the old one back |

Rules are written as files because Claude Code treats a rule link that leads out of the folder as an external import: it asks on screen, and never loads one with a `paths` header. After a rule or the text of the profile changes, run `agentihooks init --here` again; `list --solo` shows `[OUTDATED]` until then. Linked files follow the profile by themselves, but a skill, agent or command added later also needs that run.

Settings, hooks and tool servers are added to the folder's own files. A value or a server the folder already has stays as it is, and the command names it (`keeps its own`). `unlink --solo` takes out only what was added; a file nobody changed since the link comes back byte for byte. A server with a credential in its text is not written. Codex reads `.codex/config.toml` of a folder only in a trusted project, and a profile brings no Codex hooks, as in a global install.

Codex has no folder for rules, and an `AGENTS.override.md` would hide the `AGENTS.md` beside it. The text and the rules therefore go into `developer_instructions`, which Codex loads beside every `AGENTS.md` from the repository root down; what the folder already has there stays in front. A rule with a `paths` header becomes one line that names the files it is for and where to read it. A launch that passes its own `-c developer_instructions=...`, as the headless calls of agentihooks do, replaces this text for that run.

The config is the truth and belongs in git:

```yaml
profiles:
  - path: ../../../profiles/content
  - name: brain
    targets: [claude]
```

`path` counts from the folder of the config file, or is absolute; `name` alone is a profile agentihooks knows, built in, from a bundle or linked; beside `path` it renames the profile. `targets` is left out for both harnesses. The links, the files the command made and the record `.agentihooks/solo.json` belong to one machine, so the command lists them in the folder's `.gitignore`. A settings or server file that is in git already stays there and shows the additions as a change. On a fresh clone, `agentihooks init --here` at the top of the repository makes them all.

A file of the folder that already has a needed name stops the command before anything changes, and every such file is named. `--force` moves each one into `.agentihooks/solo-backup` and links over it; `unlink --solo` brings it back. A written file that was changed by hand counts as the folder's own and is never removed.

The home folder, a harness home and a folder that contains one are refused, and so is a `.claude/skills` or `.agents/skills` that leads out of the folder.

---

## `agentihooks --query`

Print the currently active profile (or chain) and exit.

```bash
agentihooks --query
```

Single profile output:
```
anton
```

Chain output:
```
chain: [coding, anton]
```

---

## `agentihooks status`

Show full system health, MCP fleet inventory with real tool counts, and cost guardrails.

```bash
agentihooks status
```

### What it checks

| Check | What it does |
|-------|-------------|
| **Profile** | Reads `state.json` for active profile and bundle path |
| **Hooks** | Parses `~/.claude/settings.json`, counts hook event entries (expect 10/10) |
| **Python** | Extracts the Python binary from hook commands and verifies it runs |
| **Redis** | Pings Redis, categorizes all `agenticore:*` keys by type |
| **OTEL** | Checks if OpenTelemetry hook telemetry is enabled |
| **Guardrails** | Lists all 8 guardrails with descriptions and enabled/disabled state |
| **Broadcast** | Reports the count of live sessions in the session list. Channel subscriptions aren't summarised here — they're visible per-session on statusline Line 3 (read from `AGENTIHOOKS_BASE_CHANNELS`). |
| **MCP** | Reads `~/.claude.json` for all servers, resolves `${ENV_VAR}` auth, queries each HTTP server via MCP protocol for real tool counts, shows fleet total vs active in current project |

### MCP fleet introspection

The status checker connects to every HTTP MCP server (even disabled ones) to get real tool counts. Auth tokens are resolved from `${ENV_VAR}` references in `~/.claude.json` headers using env vars loaded by `agentienv`. Results are cached at `~/.agentihooks/mcp-tool-cache.json` with a 1-hour TTL.

The output shows fleet total (all servers) vs active tools (enabled in current project context). Individual servers can be toggled via the `/mcp` UI — that state is stored in `~/.claude.json`'s projects block.

### In-session skill

The `/agentihooks` skill (delivered via the bundle at `.claude/skills/agentihooks/`) runs the same checker inside a Claude Code session with `--session $CLAUDE_SESSION_ID --json`, adding live session metrics: context fill %, burn rate, per-tool consumption from the context audit, and warning levels.

---

## `agentihooks swarm-key`

Prints one key of the swarm by its known name and writes nothing. The keys are kept in NATS records, which no Redis
client reads. The guides name a key in full, such as `agentihooks:swarm:<slug>:tick-lock`; a swarm with
`AGENTIHOOKS_SWARM_KEY_PREFIX` set has that prefix in place of `agentihooks`.

```bash
agentihooks swarm-key agentihooks:swarm:<slug>:tick-lock          # the whole key
agentihooks swarm-key agentihooks:swarm:<slug>:ready <task id>    # one field of a hash
agentihooks swarm-key agentihooks:swarm:<slug>:ready --count      # how many members, or bytes of a text
agentihooks swarm-key agentihooks:swarm:<slug>:tick-lock --life   # milliseconds it still lives, -1 with no end
```

| Kind of key | Printed as |
|---|---|
| Text | The text itself, or the JSON it holds |
| Hash | An object, one entry per field |
| List, set | An array |
| Sorted set | An array of member and score pairs, lowest score first |
| Stream | An array of id and entry pairs, oldest first |

A value that holds JSON as text is printed as that JSON, so `jq` reads it without a second pass. A key named for a
login, a credential, a secret, a password or a token is refused, and so is one whose content holds a credential. What
a field such as `token` holds is printed as `[hidden]`.

It exits 0 with the value, 1 when nothing is kept under the key or the field, and 2 when it refuses or the store does
not answer. It lists no names: read the guide of the feature for the name of its key.

## `agentihooks unread-keys`

Counts the Redis keys of the families no code reads any more, and writes nothing. With `--apply` it gives each of them
that has no expiry a 7 day life. It never deletes a key and never changes a life already set, so it can be run again
after a lost connection. Name one or more families to count or write only those.

```bash
agentihooks unread-keys                      # count every family
agentihooks unread-keys order-acks --apply   # give one family its 7 day life
```

| Family | Keys |
|---|---|
| `scheduler-wakes` | Wake lists of process timers, which now poll the scheduler document |
| `scheduler-hashes` | The scheduler hashes from before its state documents. Those of a machine that never imported them are kept and counted as `kept`, since it still would at its first read |
| `state-history` | Earlier revisions of the Redis state stores |
| `order-acks` | Copies of launch and run order acks; the ack itself is on the order's receipt |
| `reclaims` | Copies of the branch a reclaimed task continues from; the claimed task carries it |
| `fencing-imports` | Execution rows from before the fencing document. Those of a swarm with no fencing document are kept and counted as `kept`, since that document is made from them |
| `fleet-panic` | The fleet wide panic counters from before each swarm had its own |

A process still on an older release goes on writing `state-history`, `order-acks` and `reclaims`, so apply once every
host runs the release that stopped writing them.

## `agentihooks api fresh-checks --served`

Lists the fresh session checks registered by the configured ledger service, sorted one per line. Use this to inspect
the deployed registry without running Python in a service pod:

```bash
agentihooks api --slug SLUG --as NAME fresh-checks --served
```

It reads the service's `/api/v1/fresh-checks` endpoint through the existing ledger transport and TLS settings.
A failed or invalid response fails the command; it never substitutes the local registry. Without `--served`,
`agentihooks ledger fresh-checks` lists the checks registered by the local package and needs neither `--slug` nor `--as`.

## `agentihooks pod-code`

Says for each running service container whether it carries a code file as of a commit, and changes nothing. Use it
instead of `kubectl exec POD -- sha256sum FILE`. Run it in a checkout that holds the commit, on a machine whose
`kubectl` reaches the cluster.

```bash
agentihooks pod-code scripts/hub/admission.py --commit 34cd69785a             # every service pod
agentihooks pod-code scripts/hub/admission.py --commit 34cd69785a --pod NAME  # one pod
```

It reads every container of an agentihooks image in namespace `agentihooks-swarm`; `--namespace` names another one.
The file must be one the images install: code under `scripts`, `hooks` or `profiles`. A test or most of the docs read `absent`.

| State | Meaning |
|---|---|
| `same` | The container carries the file as of the commit |
| `differs` | The container carries other content |
| `absent` | The container has no such file |
| `unread` | The read failed, with the reason beside it |

It exits 0 when every container says `same`, 1 when one says `differs` or `absent`, and otherwise 2: a read failed,
no container was found, or the commit, the file name or the cluster could not be used.

## `agentihooks pod-read`

Reads installed package versions or process and thread counters in the running service containers selected by
`pod-code`. It uses fixed native reads and parses their answers locally, without running Python in the pod.

```bash
agentihooks pod-read versions --pod NAME
agentihooks pod-read threads --pid 1 --pod NAME
```

Both modes accept `--namespace` (default `agentihooks-swarm`); without `--pod` they read every running container of
an agentihooks image there. Each successful container prints one JSON object with its pod and container names.
`versions` reads regular distribution metadata files, taking the first name and version headers from each. Each
package maps to a list of the declared versions found, retaining stale metadata alongside newer versions without
choosing one as the active distribution. Metadata links and description text are excluded. `threads` reads process CPU ticks,
per-thread running and runnable-wait nanoseconds, and the cgroup CPU counters. It reports a snapshot in native units;
repeat the command from outside the pod to compare snapshots. It accepts a positive numeric process id and reads
at most 256 threads and requires cgroup v2 CPU files. It exposes no arbitrary program, file path, environment values or process command lines.

Exit 0 means at least one container was read and every read succeeded. Exit 2 means no container matched, a cluster
read failed, data was malformed, or a read exceeded its bound. A thread that disappears during the snapshot makes
that container unread; a missing counter is never reported as zero. Captured output is bounded while reading the
pipe, with a timeout that kills an unfinished native client. Remote error output is not printed.

## Known service store entry

Read one known diagnostic entry through the authenticated ledger service:

```bash
agentihooks ledger --slug SLUG get diagnostics/store/execution-starts/KEY
agentihooks ledger --slug SLUG get diagnostics/store/hive-presence/HIVE
agentihooks ledger --slug SLUG get diagnostics/store/hub-outages/outages
```

Execution starts and hive presence use the named swarm's store; hub outages uses its fleet store. The response
identifies the exact key, presence, revision and read time. It preserves only approved agent, hive, task, launch,
source, presence and outage fields. Other field names and values are withheld; `redacted` counts their `set`
and `unset` states. Invalid approved scalars become `set` or `unset`. Fields absent from the writer remain
absent. For example, a presence beat cannot supply a build or agent count it never recorded. Read time is the
time of the diagnostic request, separate from a recorded event or heartbeat time.

Execution starts may contain a present `null` reservation. Presence preserves `heartbeat_ms` and the pod
`member` when recorded. Outages reports `boots` as a count and preserves the actual open group's
`first_boot_s`, `newest_boot_s`, `opened_ms` and named hive return times. A pending hive return is `null`.
Machine details remain masked; an absent abstract start, end or kind field is not synthesized.

The service preserves the configured scoped or legacy mode for execution starts and presence; the outage
store always uses its fleet binding. It opens a separate connection with provisioning and reconnect retries disabled. Reads share a five
second deadline, allow at most 64 payload chunks and refuse wire or expanded values over 65,536 bytes before
JSON parsing. Unknown stores, wildcard or traversal keys and query options refuse. A missing key is an explicit
absence; malformed, oversized and unavailable reads fail with sanitized errors. The command lists no keys and
starts no program in a pod. It leaves service program observation active.

## `agentihooks bus-backup`

Copies streams of the message server into an object store and proves the copy: it reads the copy back from the store,
restores it into a throwaway server on this machine and compares streams, messages and content. It needs a
`nats-server` program on `PATH` and only reads the live server.

```bash
agentihooks bus-backup run           # take a copy, restore it, mark it as proven
agentihooks bus-backup check         # restore the newest proven copy again
agentihooks bus-backup check NAME    # restore the named copy again
```

| Variable | Description |
|----------|-------------|
| `AGENTIHOOKS_BUS_URL`, `AGENTIHOOKS_BUS_CREDENTIALS` | The live server and a login that may read the streams; `run` only |
| `AGENTIHOOKS_BACKUP_STREAMS` | Names of the streams to copy, with spaces between; `run` only |
| `AGENTIHOOKS_BACKUP_INBOX` | Prefix the login may hear its answers on, when it has one of its own |
| `SWARM_BACKUP_BUCKET`, `MINIO_ENDPOINT`, `MINIO_ACCESS_KEY_ID`, `MINIO_SECRET_ACCESS_KEY` | The object store |

The login needs `$JS.API.STREAM.INFO.<stream>` and `$JS.API.STREAM.MSG.GET.<stream>`. With
`$JS.API.CONSUMER.CREATE.<stream>` and `$JS.FC.<stream>.>` as well, a stream comes through one short lived reader instead
of one request for each message, which a stream of more than about 100,000 messages needs. The server drops that reader a
second after the read, so the login needs no right to remove one. Consumers are not copied.
The streams that hold logins, `KV_swarm-records`, `KV_swarm-login-records` and `KV_hive-credentials`, are refused.
Each copy has a folder of its own under `message-server/`, named after its UTC time.

It prints the message count of each stream and ends with `OK <name> restored, <n> streams, <n> messages` and exit 0, or
with `FAILED: <reason>` and exit 1. Before each step it names the step and its stream on standard error, so the last of
those lines says where a failed run stopped. After each stream, still on standard error, it prints what it stored and what
the stream itself reports for the range that was read:

`counted <stream>: <n> messages stored, the stream holds <n> of them and <n> ended since`

What ended by age, or was deleted or rewritten, after it was read is no failure, and neither is a stream that grew. A copy
that is short of what the stream still holds is counted against it once more two seconds later. If it is still short, the
run ends with `FAILED: <stream>: the copy holds <n> messages and the stream <n>`, both counted from the oldest message the
stream still holds. What the stream holds is its own message count less one for each number it gave out after the range,
so it is exact when nothing was written after the range and otherwise the least it can be. A shortfall is not seen when at
least as many messages went meanwhile, either read ones from the middle of the stream or ones written after the range.

A read the live server does not answer in time is asked again, six times in
all. It never prints content, a key or a login.

A copy passes through a file in the temporary folder, about one and a half times the size of its largest stream, and
never sits whole in memory. What each big stream loses without a copy:

| Stream | Lost without a copy |
|--------|---------------------|
| The inbox of a swarm, `AGENTIHOOKS-<swarm in hex>-h-<hash of STATE_inbox>` | The messages between its agents; nothing makes them again |
| `KV_hub-github` | The pull requests followed for each swarm, its known repositories and the events still pending |
| `KV_hub-versions` | Nothing, leave it out: it marks which events were handled, and no event is in a copy. Old marks beside a restored `KV_hub-github` could make the hub skip new events |
| `KV_ci-lab-verdicts` | Nothing, leave it out: a unit without a verdict runs again, and `reindex` reads the stored reports |

## `agentihooks lint-claude`

Analyze a CLAUDE.md file for token cost and suggest sections to extract into on-demand skills.

```bash
agentihooks lint-claude [path]
```

Defaults to `~/.claude/CLAUDE.md` if no path is given.

### Output

- Total character and token estimate
- Per-section breakdown with classification (always-needed vs workflow-specific)
- Extraction candidates with token savings estimate

---

## `agentihooks extract-skill`

Extract a section from CLAUDE.md into a standalone skill directory.

```bash
agentihooks extract-skill "<Section Heading>" --name <skill-name> [--source <path>] [--output-dir <path>]
```

### Flags

| Flag | Description |
|------|-------------|
| `--name` | Required. Name for the skill directory. |
| `--source` | Path to CLAUDE.md (default: `~/.claude/CLAUDE.md`). |
| `--output-dir` | Output directory (default: source's `.claude/commands/`). |

---

## Standalone Python execution

The hook and MCP server modules can be run directly with Python:

```bash
# Run the MCP tool server
python -m hooks.mcp

# Run with specific categories
MCP_CATEGORIES=channels,enforcement python -m hooks.mcp

# Process a hook event manually
echo '{"hook_event_name":"SessionStart","session_id":"test-123"}' | python -m hooks

# Pipe a PreToolUse event
echo '{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":"ls"}}' | python -m hooks
```

---

## Exit codes

| Code | Meaning |
|------|---------|
| `0` | Success |
| `1` | Error (installation failed, missing config, etc.) |
| `2` | Block (used by hook handlers to cancel tool execution) |

## `agentihooks swarm wait` prerequisite merges

A merge wait beyond the first five queue entries asks the claimant to stack the
next change on the prerequisite branch and publish it, or block with the complete
prerequisite URL, published stack and next step in the notes. A prerequisite can
occupy the task's current pull request field; that field alone does not establish
that the task is finished by its merge.

Confirm a long wait on the task's final deliverable explicitly:

```bash
agentihooks swarm "<slug>" wait --on merge "<pull-request-url>" --final
```

`--final` applies only to a merge wait on the task's current pull request. Use it
only when that pull request is the final deliverable. Short queues and unavailable
queue metadata preserve the ordinary merge wait.

For a prerequisite, publish the continuation and block with its complete URL in
the notes. The block preserves the branch and notes and releases the seat. The
tick reopens the matching blocked task after the prerequisite merges. An open,
closed unmerged or unreadable prerequisite leaves it blocked. A subsequent
checked wait invalidates the earlier continuation offer; unrelated block notes
do not consume it.

To block behind another task, name it in the note by its task id or its full
title. It must be a dependency of the blocked task that is not done. The tick
reopens the task in the pass after every dependency the note names is done.
