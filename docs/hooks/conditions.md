---
title: Conditions
nav_order: 5
parent: Hook System
permalink: /docs/hooks/conditions/
---

# Conditions
{: .no_toc }

A condition is a script in a bundle or profile that runs on every tool call it
matches. It can add context for the agent, rewrite the tool input before the tool
runs, replace the tool output the agent sees, or deny the call. A `stop` condition
runs when the agent stops and can keep it working. A `start` condition runs at
SessionStart and can only add context. The filename is the whole configuration:
`pre-bash.git-guard.sh` runs before every Bash call that runs `git`.
See also: [Filters](../reference/filters.md).

1. TOC
{:toc}

---

## Quick example

```bash
mkdir -p ~/my-bundle/.claude/conditions
cat > ~/my-bundle/.claude/conditions/pre-bash.kubectl-readonly.sh <<'EOF'
#!/usr/bin/env bash
cmd=$(jq -r '.tool_input.command')
if grep -Eq 'kubectl (edit|patch|apply|delete)' <<<"$cmd"; then
  echo "kubectl writes go through GitOps" >&2
  exit 2
fi
EOF
agentihooks conditions list --tool Bash --command "kubectl delete pod x"
```

No install step: the hook reads condition directories in place on every call.

## Where conditions live

| Layer (lowest to highest priority) | Directory | Source label |
|---|---|---|
| Bundle (global) | `<bundle>/.claude/conditions/` | `bundle` |
| Shared bundle (team) | `<shared bundle>/.claude/conditions/` | `shared-bundle` |
| User bundle (personal) | `<user bundle>/.claude/conditions/` | `user-bundle` |
| Each profile in the active chain | `<profile>/.claude/conditions/` | `profile:<name>` |
| Runtime (machine-wide, used when no bundle is linked) | `~/.agentihooks/conditions/` | `runtime` |
| Directory (the repository the session runs in) | `<git-root>/.agentihooks/conditions/` | `directory` |

The profile chain is the one installed for the running harness
(`agentihooks init --profile anton,brain` gives two profile layers). Profiles
resolve the same way as enforcements: built-in, then `<bundle>/profiles/<name>`,
then linked profiles.

A later layer overrides an earlier one when the `<step>-<matcher>-<name>` part of
the filename is the same, so a profile can replace a global condition by shipping
a file with the same name.

The directory layer is the repository's own `.agentihooks/` folder, next to its
`enforcements.json`. It runs only when the repository is trusted:

- it has no `origin` remote (local-only work), or
- the `origin` owner matches the linked bundle's `origin` owner, or
- the owner is listed in `CONDITIONS_TRUSTED_OWNERS` (comma list; `*` trusts all).

A repository cloned from anyone else keeps its conditions on disk but they never
run; `agentihooks conditions list` shows the layer as skipped with the owner.

## When a condition ends

Every condition ends seven days after it was written or renewed. A runtime condition records its end when it is
made. A package, bundle or profile condition ends by its row in `condition-ends.json`, at the root of the package
(`profiles/package/`) or of the bundle:

```json
{
  "conditions": {
    "pre-bash-guard.sh": {"at": "2026-12-24"},
    "pre-bash-kept.sh": {"at": "2026-12-24", "ends_at": "2027-12-18", "forced": "his own words that keep it"}
  }
}
```

- `at` is the day the condition was written. Commit `renewed_at` with the day of the renewal to keep it for seven more
  days; it counts in place of `at`.
- `ended` says in plain words why a condition of the package was left to end. It changes no day. The fresh session
  check `shipped-guards-renewed` refuses a package row that was neither renewed past 31 December 2026 nor says why it
  ended.
- `ends_at` above seven days holds only beside `forced`, at least three of the operator's words. An earlier
  `ends_at` always holds.
- An `at` before 24 December 2026 counts as that day.
- A file with no row ends seven days after it was last written. A table that cannot be read ends nothing, so a
  broken file never switches a guard off.
- The package's own table keys each row by the file's name after its tools (`pre-bash-guard.sh` rows as
  `guard.sh`), the full file name instead where two files share one; a bundle or profile table keys every row by
  the full file name.

The scan skips an ended condition and the cached index lapses when the next live one ends. Conditions of the
`directory` layer carry no end.

## Creating conditions from a session

Tell a master what you want, in your own words:

> after every `kubectl apply`, remind me the change must go through GitOps

The master writes the script and calls `condition_set` on the `agentihooks` MCP
server. The condition is live from the next matching tool call; nothing to open,
save or install.

| Tool | Does |
|---|---|
| `condition_set` | writes `<step>-<matcher>-<name>[.async].<ext>` with the script body, executable |
| `condition_clear` | deletes a condition file (`scope` picks a layer when the name exists in several) |
| `condition_list` | layers, trust, active conditions in order, files that do not parse |
| `condition_show` | the script of one active condition |

Where `condition_set` writes (`scope`):

| `scope` | Target |
|---|---|
| `global` (default) | `<bundle>/.claude/conditions/`; `~/.agentihooks/conditions/` when no bundle is linked |
| `shared` | `<shared bundle>/.claude/conditions/`; refused when no shared bundle is linked. A destination only, like `user` |
| `user` | `<user bundle>/.claude/conditions/`; refused when no user bundle is linked |
| `profile` | `<profile>/.claude/conditions/` of the chain's first profile, or `profile="<name>"` |
| `directory` | `<git-root>/.agentihooks/conditions/` of the session's repository |

Files written into the bundle or a repository are ordinary working-tree changes:
commit them the usual way to keep them.

**The gate.** A swarm engineer, ci, planner, dispatcher or reviewer does not change
conditions (`condition_set`, `condition_clear`); every other session does, in a
swarm or outside one, with no words from you: a master, a slave, an expert, a quick
swarm master and a session with no swarm binding at all. A phrase in a prompt, a
ledger comment or a relay opens nothing for a refused session either.

A session's lane comes from its launch (`AGENTIHOOKS_SWARM` with
`AGENTIHOOKS_SWARM_LANE`): `eng`, `ci`, `plan`, `dispatch` and `review` are refused;
`master`, `slave` and `expert` pass, and so does a session with no `AGENTIHOOKS_SWARM`
at all or a lane this gate does not recognise. A quick swarm's own master seat
(`agentihooks quick up`) passes the same way its non-master seats refuse, unchanged
from before. The refusal names the way out: `agentihooks msg send master@<slug>`, the
real slug of the swarm that refused it.

For a refused session:

- `condition_set` / `condition_clear` are denied in PreToolUse and refused by the
  MCP server itself. The server asks which process opened the connection, never a
  header, and refuses a worker lane or a quick swarm seat that is not its master
  read from that process; a caller it cannot identify at all passes there, since
  PreToolUse already refused a worker lane before the call reached the server;
- `Write`, `Edit`, `MultiEdit`, `NotebookEdit` and the Serena edit tools on a path in
  a conditions folder are denied: `.claude/conditions/`, `.agentihooks/conditions/`,
  `profiles/package/conditions/` and the runtime folder, in a worktree too;
- `Bash` commands that touch a conditions folder are denied unless every program in
  them only reads (`ls`, `cat`, `grep`, `find` without `-delete`/`-exec`,
  `git add/commit/status/diff/log/push`, …) and every redirect target is an ordinary
  file. `agentihooks swarm <slug> publish` of a condition file is denied.

`agentihooks trace sweep --apply` clears a condition only outside a refused worker
lane.

`agentihooks trace refusals [--hours N]` lists each guard that refused on this machine, a condition by its file and a
hook by the function that raised the block, with how often and when last; `--hours 0`, the default, means every row
still kept, not all time — rows are pruned 14 days after their session ends.
A refusal is recorded once, in `~/.agentihooks/refusals/<session>.jsonl`, and only when it really stops or changes
something that leaves the hook — never for a condition answering a SessionStart call, which can never deny or
rewrite, and for a PostToolUse deny only when the target can turn it into a block. Nothing is recorded outside a
real hook process, so a filter check run from the inbox, a ledger write or the judge command never leaves a row.
Session files under `~/.agentihooks/refusals/` are pruned on the same 14-day schedule as injection-trace records.

The Bash check is a pattern match and cannot see every indirect write.

## Filename grammar

```
<step>-<matcher>-<name>[.async].<ext>
```

| Part | Rule |
|---|---|
| `step` | `pre` (PreToolUse), `post` (PostToolUse), `stop` (Stop) or `start` (SessionStart) |
| `matcher` | everything between the first and the last `-`; see [Matcher grammar](#matcher-grammar) |
| `name` | the last `-` segment; use `_`, never `-` (`ls_formatter`) |
| `.async` | optional; run detached, output ignored |
| `ext` | required; `.sh`/`.bash` run with `bash`, `.py` with the agentihooks Python; any other extension runs directly when the file is executable (shebang) |

Ignored silently: names starting with `.` or `_`, names ending in `~`, and `*.md`
(so a `README.md` can sit next to the scripts). Any other file that does not parse
is listed by `agentihooks conditions list` with the reason.

Because the matcher is "everything between", MCP tool names that contain hyphens
work as-is:

```
pre-mcp__gateway-tools__github-create_pull_request-audit.py
```

Stop and SessionStart have no tool, so a `stop` or `start` condition has no
matcher: `stop-<name>[.async].<ext>` (`stop-idle.sh`), `start-<name>[.async].<ext>`
(`start-greeting.sh`). `stop-bash-idle.sh` does not parse.

## Matcher grammar

One grammar serves conditions and the [enforcement `matcher`](#enforcement-matcher).
Matching is case-insensitive and runs on the tool name after target normalization,
so `bash` also matches the Codex shell tools.

| Token | Matches |
|---|---|
| `any` | every tool |
| `bash`, `read`, `edit`, `write`, `webfetch`, `agent`, … | that tool |
| `mcp` | every MCP tool |
| `mcp__<server>` | every tool of one MCP server |
| `mcp__<server>__<tool>` | one MCP tool |
| `bash.<cli>` | a Bash call in which any simple command runs `<cli>` |
| `a+b` | either alternative (`edit+write`, `bash.git+bash.gh`) |

`bash.<cli>` looks at the program of every simple command in the command line.
Quoted text, heredoc bodies and redirection targets are not programs. Leading
`VAR=value` assignments and the wrappers `sudo`, `env`, `command`, `time`, `nohup`,
`exec` and `timeout <n>` are skipped, and the path is reduced to its basename.
When `bash` or `sh` runs a script file, the file name counts as a program too,
beside the shell; the script's own arguments, and shells run with `-c`, `-s` or
`-n`, add nothing:

| Command | Programs |
|---|---|
| `cd repo && git push` | `cd`, `git` |
| `grep "a; rm x" f \| wc -l` | `grep`, `wc` |
| `FOO=1 sudo -u bob git status` | `git` |
| `timeout 30 /usr/bin/python3 -m x` | `python3` |
| `bash -x scripts/argocd_app.sh sync x` | `bash`, `argocd_app.sh` |
| `bash -c 'git push'` | `bash` |

`mcp__<server>` matches the whole server here, unlike a Claude Code settings
matcher, where the same string matches no tool.

In an enforcement or a doctrine trigger, `mcp__agentibrain` also matches the brain's tools on the
[shared server](../reference/connectors.md#the-brain). A condition matches the name as the harness gives it.

## Script contract

**stdin** is the hook payload as JSON, after target normalization:
`tool_name`, `tool_input`, `tool_response` (post only), `tool_use_id`,
`session_id`, `cwd`, `transcript_path`, `permission_mode`, `hook_event_name`.

**Environment** adds scalars for shell scripts:

| Variable | Value |
|---|---|
| `AH_STEP` | `pre`, `post`, `stop` or `start` |
| `AH_EVENT` | `PreToolUse`, `PostToolUse`, `Stop` or `SessionStart` |
| `AH_TOOL_NAME` | normalized tool name |
| `AH_TOOL_USE_ID` | the call's id, for keying concurrent runs |
| `AH_SESSION_ID`, `AH_CWD`, `AH_TRANSCRIPT_PATH`, `AH_PERMISSION_MODE` | from the payload |
| `AH_TARGET` | `claude` or `codex` for the supported harnesses |
| `AH_CONDITION` | the condition's filename |
| `AH_CONDITION_SOURCE` | `bundle` or `profile:<name>` |

The working directory is the session's `cwd`. The conversation is available through
`transcript_path`; for example, the last assistant text:

```bash
jq -rs '[.[] | select(.type=="assistant") | .message.content[]? | select(.type=="text") | .text] | last' "$AH_TRANSCRIPT_PATH"
```

**stdout** is one of:

- nothing: no effect;
- plain text: context for the agent;
- a JSON object:

| Field | Step | Effect |
|---|---|---|
| `context` | both | text added to the agent's context |
| `tool_input` | pre | shallow-merged over the tool input |
| `tool_output` | post | replaces what the agent sees as the tool result |
| `decision` | both | `allow`, `ask` or `deny` |
| `reason` | both | explanation attached to the decision |

`tool_output` must match the tool's output shape, since the host ignores a value
that does not. A string is accepted for Bash, where it replaces `stdout` and clears
`stderr`, and for MCP tools, which are not validated. For other built-in tools, pass
the full object.

**Exit codes:**

| Code | Effect |
|---|---|
| `0` | stdout is applied |
| `2` | pre: deny the call; post: block with a reason; stop: keep the agent working. stderr is the reason |
| other, or timeout | the condition is skipped, logged, and named in a one-line context note, unless it [must answer](#a-guard-that-must-answer) |

### A guard that must answer

A `pre` condition whose silence must not let a call through says so with one
unindented line in its own file:

```python
MUST_ANSWER = "gh curl mirror"
```

In a shell script write it without spaces: `MUST_ANSWER="gh curl mirror"`.

When such a condition gives no answer, because its timeout cut it off, it could not
start, or it ended with a code other than 0 and 2, the call is refused with the
reason. With words, only a call whose tool name or input values hold one of them is
refused. The call is read without its quotes and backslashes and in any case, and a
word ends at anything but a letter or a digit, so `mirror` stands in `a_mirror` and
not in `mirrored`. With an empty text every call the matcher names is refused. The line is
read only after a failure, so it adds no wait, and `post`, `stop`, `start` and
`.async` conditions ignore it.

## Stop step

A `stop` condition runs on every Stop, before any other Stop work. Its stdin is the
Stop payload: `session_id`, `cwd`, `transcript_path`, `stop_hook_active` (true when
the agent is already continuing because a stop hook blocked) and
`last_assistant_message`. Exit 2, or `{"decision": "deny", "reason": ...}`, blocks
the stop: the agent keeps working with the reason in front of it, and the rest of
the Stop handler (swarm idle heartbeat, session-end work) does not run. Anything
else lets the stop through; context printed by a stop condition is not delivered.
A condition that errors or times out fails open, as on the tool steps. A stop
condition that blocks on every Stop keeps the agent working forever: read
`stop_hook_active` or count its own blocks.

## Start step

A `start` condition runs at SessionStart, after swarm refocus on compaction and
before the handler's remaining context injection. Its stdin is the SessionStart
payload: `session_id`, `cwd`, `source` (`startup`, `resume`, `clear`,
`compact`), `transcript_path`. A `start` condition can only add context —
`tool_input`, `tool_output` and `decision` are never read from it, so it can
never deny, rewrite or block the session. A condition that errors or times
out fails open, as on the other steps.

## Execution

- Synchronous conditions that match one call run in parallel, each on the original
  payload, each in its own process group. A timeout kills the whole group.
- Results merge in a fixed order: the bundle layer, then the shared bundle layer, then the user bundle layer, then each profile layer, then by
  filename.
  - `context` parts are concatenated.
  - `tool_input` patches merge in order, so a later key wins.
  - `tool_output` from the last writer wins, and more than one writer is logged.
  - `decision` precedence is `deny` > `ask` > `allow`.
- `.async` conditions start detached before the synchronous ones. They cannot
  change the call.
- Parallel tool calls run separate hook processes, so a condition can run
  concurrently with itself. Key any shared state by `AH_TOOL_USE_ID`.

Conditions run first in PreToolUse. A rewritten input is what every guardrail
after them judges (secrets, branch, kubectl, prod lockdown, credential guard, retry
breaker), so a rewrite cannot route a command around a guard. Hooks registered
separately in `settings.json`, such as a bundle's own `credential-guard.sh`, run
in parallel on the original input and can still block it.

## Rewrites and permissions

Claude Code applies a rewritten input that carries no permission decision and
still runs its own permission rules on it, so the session prompts as it would
have without the hook.

| Session mode | Condition returns `tool_input` and… | Result |
|---|---|---|
| any but `auto` | no decision | rewrite applied, no decision: the session's own permission rules decide |
| any | `"decision": "allow"` | rewrite applied and auto-approved |
| any | `"decision": "ask"` | rewrite applied, user asked (denied in `-p`) |
| `auto` | no decision | rewrite dropped, the agent is told why: auto mode can deny a call a hook changed |

A rewrite never widens permissions without the condition saying so. Deny and ask
rules in settings still apply to the rewritten input.

## Harness support

| Capability | Claude Code | Codex |
|---|---|---|
| Context (pre) | yes | no (no PreToolUse context channel) |
| Context (post) | yes | yes |
| Context (start) | yes | yes |
| Deny (pre) | yes | yes |
| `ask` | yes | treated as deny |
| Input rewrite | yes | dropped with a note |
| Output rewrite / post block | yes | dropped / becomes context |
| Stop block | yes | yes (exit 2) |

PostToolUse does not fire for tools that fail, so a `post` condition never sees
failed calls.

## First read for seated sessions

The package supplies `pre-any-first_read.sh`, `post-bash-first_read_mark.py`,
`post-read-first_read_mark.py` and `start-first_read_reset.py` on Claude Code
and Codex. They apply to swarm members and quick seats; standalone sessions
pass through.

The `first-read` gate defaults to `enforce`. Before a session runs
`agentihooks seat brief`, ordinary calls are refused with a reason naming that
command; `observe` lets them run and records a would-be denial. Seat brief, the
mounted profile canary, the launch opening prompt Read, ToolSearch and condition
tools remain exempt.
Codex shell names are normalized to Bash before the conditions run.

A completed successful brief delivered in full writes
`AGENTIHOOKS_HOME/first-read/<session-id>`; the default home is `~/.agentihooks`.
A failed or still-running command leaves the session unread. Codex sends the
command output as plain text with no exit code, so a plain response counts as
success when its first line is the brief's `Seat <seat>.` header, its no seat
line or the `Checkpoints:` line a master seat's brief opens with. A saved brief
is recognised by the same first line. Persisted output and Codex truncation
warnings leave the session unread. For a saved brief,
`first-read/.pending/<session-id>` records the saved file's path; the refusal
names that file and permits Read of it. The gate reads
a saved brief itself, and only from a file directly inside a `tool-results`
folder or inside its own `first-read/.briefs/` folder.

The brief may be read in pages. Each Read of the pending file counts when its
response delivers lines that match the saved file, starting at the requested
`offset` and no longer than the requested `limit`; the delivered line ranges are
kept in `first-read/.ranges/<session-id>` with the saved file's path and digest.
The post Read condition marks the session once the ranges cover every line from
the first to the last, in any order. The Claude Read tool splits a file on
newlines, so a brief that ends with a newline reports one more, empty line in
`totalLines`, and in `numLines` of a Read that reaches the end; a page may carry
that line, and it covers no line of the brief on its own. Lines are counted as the Read tool and sed count
them: split on newlines alone, with a carriage return before a newline dropped, so a form feed, a lone carriage
return or U+2028 inside a line does not end it. The file read cache never refuses a Read of the pending saved
brief, so a page that did not count can be read again. Failed, truncated or persisted Reads, pages
with different content, and pages of a changed saved file do not count.

Codex never saves a truncated brief to a file, so `agentihooks seat brief` saves
the text it printed to `first-read/.briefs/<session-id>`. The session id comes
from `CODEX_SESSION_ID`, else `CLAUDE_CODE_SESSION_ID`; without a valid one
nothing is saved. When a Codex brief arrives truncated, the post Bash condition
records that file as pending without reading the swarm store, and the refusal
names it with a page length in lines. Only when the command saved no new file
does the condition render the brief again and write it there. Codex cuts a
tool output by tokens: `tool_output_token_limit` in the Codex `config.toml` when
set, else 10000 tokens, counted at four bytes per token. The page length is three
quarters of that byte budget, a quarter held back as margin. The page length
is the largest line count whose consecutive lines fit that budget at every
starting line, counting their UTF-8 bytes and newlines. A whole brief that fits
the budget takes one page; a single line longer than the budget cannot fit.
Codex reads files through its
shell, so for that file alone the gate allows `cat <path>` and
`sed -n 'FIRST,LASTp' <path>` with the exact absolute path from the refusal; their
output counts as a page when it matches the file, and a page cut by the output cap
does not count.

Completion and SessionStart with `source=compact` clear only that session's
marker, pending saved brief, page ranges and gate written brief. The pre
condition exits in Bash before starting Python for standalone sessions and for
sessions whose marker already exists.

SessionStart also caches resolved seat membership under
`first-read/.members/<session-id>`, so a swarm identity supplied by the session
registry follows the same fast path as one supplied by environment variables.

Use the existing gate controls to select `first-read-gate=observe` or
`first-read-gate=off` on a swarm; hooks pick it up within five seconds, with no
release.
`AGENTIHOOKS_GATE_FIRST_READ` selects the mode only outside a swarm or when the
swarm configuration cannot be read.

## Performance

Which conditions fire is answered from an index cached at
`~/.agentihooks/cache/conditions-index.<target>.<checkout-and-repo-crc>.json`. A cached lookup
costs one `stat` of `state.json`, one `stat` per candidate directory, and one small
JSON read; no directory is listed. The index is rebuilt when:

- a file is added, removed or renamed in a condition directory (its mtime changes);
- `state.json` changes (a new profile chain or bundle);
- a candidate profile directory appears or disappears.

Editing a script needs no rebuild, because scripts are executed fresh every time.
With nothing matching, a tool call pays only that lookup. A match pays one process
start per condition (a few ms for `bash`, tens of ms for Python).

## Inspecting

```bash
agentihooks conditions list
agentihooks conditions list --step pre
agentihooks conditions list --tool Bash --command "cd x && git push"
agentihooks conditions list --tool mcp__gateway-tools__github-create_pull_request
```

The output shows each layer directory and how many conditions it holds, the
conditions in execution order, the files that do not parse (with the reason), and,
with `--tool`, which conditions would fire. `AGENTIHOOKS_TARGET=codex` inspects
the codex profile chain.

## Examples

**Keep `git log` short** (`pre-bash.git-short_log.py`):

```python
import json, sys

payload = json.load(sys.stdin)
command = payload["tool_input"]["command"]
if command.strip() == "git log":
    print(json.dumps({"tool_input": {"command": "git log --oneline -20"}, "decision": "allow"}))
```

**Trim long test output** (`post-bash.pytest-trim.py`):

```python
import json, sys

payload = json.load(sys.stdin)
lines = payload["tool_response"].get("stdout", "").splitlines()
if len(lines) > 60:
    kept = "\n".join(lines[:10] + ["[... trimmed ...]"] + lines[-40:])
    print(json.dumps({"tool_output": kept, "context": f"pytest output trimmed from {len(lines)} lines"}))
```

**Audit every GitHub MCP call** (`post-mcp__gateway-tools-audit.async.sh`):

```bash
jq -c '{t: now, tool: .tool_name, input: .tool_input}' >> "$HOME/.agentihooks/logs/mcp-audit.jsonl"
```

**Remind before edits to migrations** (`pre-edit+write-migrations.sh`):

```bash
jq -r '.tool_input.file_path' | grep -q '/migrations/' && echo "Migrations are append-only; add a new file."
exit 0
```

## Enforcement matcher

An [enforcement](../pillars/context.md) can carry the same `matcher`. It is then
delivered only on matching tool calls and its `cadence` counts matching calls only:
the first matching call, then every Nth matching call. It is not injected at
SessionStart or on a user prompt.

```json
{"id": "kubectl-doctrine", "message": "Cluster writes go through GitOps.", "cadence": 1, "matcher": "bash.kubectl"}
```

```bash
agentihooks enforcement set "Cluster writes go through GitOps." 1 --matcher bash.kubectl
```

The MCP tool `enforcement_set` takes the same `matcher` argument.

## Extending to other hook events

The step table in `hooks/context/conditions.py` holds `pre`, `post`, `stop` and
`start` today. Adding an event takes one table row and a `run_step` call in
that event's handler. These tokens are reserved for that:

| Step | Event | Matched field |
|---|---|---|
| `fail` | PostToolUseFailure | tool name (the event must also be wired in `settings.base.json`) |
| `permission` | PermissionRequest | tool name |
| `end` | SessionEnd | `reason` |
| `substart` / `substop` | SubagentStart / SubagentStop | `agent_type` |
| `compact` | PreCompact | `trigger` (`manual`, `auto`) |
| `notify` | Notification | `notification_type` |
| `prompt` | UserPromptSubmit | none: `prompt-<name>.<ext>` |

## Configuration

| Variable | Default | Description |
|---|---|---|
| `CONDITIONS_ENABLED` | `true` | Run conditions on PreToolUse, PostToolUse, Stop and SessionStart |
| `CONDITIONS_TIMEOUT_SEC` | `10` | Per-condition timeout; the process group is killed on expiry, and the call proceeds unless the condition [must answer](#a-guard-that-must-answer) |
| `CONDITIONS_MAX_PARALLEL` | `8` | Synchronous conditions run at once for one call |
| `CONDITIONS_TRUSTED_OWNERS` | `""` | Extra git remote owners whose repositories' directory layer may run (`*` = all). The linked bundle's owner is always trusted |
