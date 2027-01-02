# CODEX-COMPAT — OpenAI Codex CLI as an AgentiHooks target

Reference for Codex, one of the two supported harnesses alongside Claude Code.

**Provenance.** This page was reconstructed from the adapter implementation
(`scripts/targets/codex_target.py`, `hooks/targets/`) and its test suite after
the original design note was lost — six source comments referenced a path that
no longer existed. It records what the shipped code encodes. The facts it
encodes were verified against **codex-cli 0.147.0 (2026-08-10)** and re-verified
in part against **0.154.0 (2026-09-11)**; where a claim is code-derived rather
than re-verified against the binary, §10 says so.

## §1 What a target is

See `scripts/targets/__init__.py`. A target is the agent CLI whose config
surface `agentihooks init` writes. Profile resolution, bundle linking, settings
merging and MCP server-dict assembly are target-agnostic; everything touching a
target-specific path or schema goes through the adapter from `get_adapter()`.

## §2 Hook contract

### §2.1 Events

Wired in `CODEX_HOOK_EVENTS` — the ten events handled by both `codex` `hooks.json`
and `hook_manager.EVENT_HANDLERS`:

`SessionStart`, `SessionEnd`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`,
`Stop`, `SubagentStart`, `SubagentStop`, `PreCompact`, `PermissionRequest`.

Codex 0.160.0 fires `PreCompact`, then `PostCompact`, then `SessionStart`
with `source: "compact"` during automatic compaction. AgentiHooks uses the
registered `PreCompact` to mark refocus pending and compact `SessionStart` to
restore current swarm intent immediately. A master receives the ledger overview,
active phases, priorities and its coordination obligations without a task claim;
a worker retains its phase and task intent. The session refocus state consumes
that pending refresh once. Ordinary startup keeps refocus on the first prompt.

`PostCompact` is deliberately unregistered: compact `SessionStart` covers the
observed delivery contract, so the overlapping event adds no second refresh.
Under exactly the `CODEX_HOOK_EVENTS` registration, with `PostCompact` only
observed, a worker's three compactions each showed `PostCompact` firing and the
following compact `SessionStart` carrying one refocus block; the run held four
blocks in total, the first prompt's and one per compaction (§10).

`Notification` has no codex hook event. Codex instead has a fixed `notify`
program invoked with `agent-turn-complete` JSON as `argv[1]` and stdin closed;
`hooks/targets/notify_shim.py` bridges it into the ordinary `Notification`
handler. Each install writes the Python in use into that entry when it is missing or
ours; an entry of the operator stays, also one that wraps ours.

### §2.2 Registration

`~/.codex/hooks.json`, with `[features] hooks = true` in `config.toml` — without
that flag the whole hook layer is dead weight. Events map to groups of command
hooks pointing at `~/.codex/agentihooks-hook.sh`, which sets
`AGENTIHOOKS_TARGET=codex` and execs `python -m hooks`.

Codex trusts hooks **by content hash**. Until trusted, it SILENTLY skips them,
and a TUI session stops at its hook review prompt. `init`, the herdr step of
`init` and every rendered Codex profile home write `hooks.state` trust for each
command entry in `hooks.json`, foreign groups such as herdr's included, with the
hash Codex computes (`scripts.targets.codex_hook_trust`). A rendered home
re-renders when the operator `hooks.json` changes.

### §2.3 stdout contract

Codex parses hook stdout as exactly one JSON object, unlike Claude Code which
concatenates every raw stdout line. Handlers buffer through
`hooks/targets/emitter.py` and flush once at process exit. The predicate is
`buffers_single_envelope()` expresses this as a target capability.

### §2.4 Permission channel

| | claude | codex |
|---|---|---|
| `permissionDecision` | allow/deny/ask | **deny only** |
| `additionalContext` size before spilling | uncapped | **~2,500 tokens unless `additionalContextLimit` says otherwise** |
| `additionalContext` on PreToolUse | yes | **no** |
| `modifiedArgs` | no | no |

Encoded in `hooks/targets/capabilities.py`. Blocking via exit code 2 + stderr
works on every codex event, same as Claude — which is why
`requires_envelope_block("codex")` is False.

### §2.5 Payload normalization

Codex cloned Claude Code's hook stdin contract almost verbatim, and 0.154.0
goes further: it translates its own shell tool into Claude's vocabulary at the
hook boundary. A turn the rollout records as `custom_tool_call name=exec`
arrives at the hook as `tool_name: "Bash"`, `tool_input: {"command": "<string>"}`
(captured live, 2026-09-11). Reading the rollout alone suggests the opposite and
is how this was misread once already.

The patch tool is the exception and was a real hole: `apply_patch` arrives under
its own name with the whole patch body in `command`, so it reached neither the
Bash branch nor the Write/Edit one — a secret written through a patch was never
scanned. `_CODEX_TOOL_NAMES` in `hooks/targets/normalizer.py` maps it to `Edit`,
aliases the body into `content`/`new_string` and lifts the target path out of
`*** Update File:` into `file_path`. The shell names (`exec`, `shell`,
`local_shell`, `unified_exec`) are mapped defensively in case a version stops
translating, along with a list-shaped `command` (0.147) and a code-mode freeform
`input` program.

The question tool arrives as `request_user_input` with a Claude-shaped
`{"questions": [...]}` input and is mapped to `AskUserQuestion`, so the
operator-away refusal covers Codex. 0.160.0 offers it in Plan mode, and in
Default mode only with the `default_mode_request_user_input` feature on; the
hook sees it and an exit 2 block refuses it in both (verified live, 2026-10-06).
Its `tool_response` is a JSON string, `{"answers": {<id>: {"answers": [...]}}}`;
`normalize_payload` turns it into Claude's `{"answers": {<id>: "a, b"}}`, so the
operator words recorder and the release, branch and PR signal detection read a
Codex answer like a Claude one.

0.154.0 also sends `transcript_path`, so `codex_rollout_path()` is now a
fallback rather than the only source.

Where `transcript_path` is absent, `codex_rollout_path()` resolves it from the
session id — rollouts live at
`<CODEX_HOME>/sessions/YYYY/MM/DD/rollout-<stamp>-<session id>.jsonl` — and only
for the transcript-driven events (`SessionEnd`, `Stop`, `SubagentStop`,
`PreCompact`), so a filesystem lookup is not charged to every tool call.

#### Shell working folder

Codex 0.162.1 sends a shell `PreToolUse` with only `tool_input.command` and the
session's `cwd`, the folder the session started in, as captured live with a
stdin dump hook for pull request 4804. The `workdir` the model gave
`exec_command` is not in the payload. It is in the rollout, inside the code mode
`exec` program, which Codex has written to disk when the hook fires.

`normalize_payload` copies that `workdir` into `tool_input` so the hooks that
read `tool_input.workdir` see the folder the command really runs in: the
`one-push` gate, the prepush guard and the lifecycle guard that records the
agent as a worktree lease holder and blocks calls on a worktree or scratch
folder while it is being removed (see
[Lease holders and resumed agents](cli-commands.md#lease-holders-and-resumed-agents)). For
a `Bash` call with no `workdir` of its own it:

1. Opens the rollout from `transcript_path`, or from `codex_rollout_path()` with
   the session id when the payload has none.
2. Reads the last 1 MiB of the file and takes the newest line whose payload is
   `{"type": "custom_tool_call", "name": "exec"}`.
3. Parses every `exec_command({...})` call in that program's `input`. Keys may
   be bare (`cmd:`) or JSON quoted (`"cmd":`); string values are JavaScript
   string literals.
4. Keeps the calls whose decoded `cmd` equals the hook's `command`
   exactly. When they all name the same non-empty `workdir`, that value
   becomes `tool_input.workdir`.

A rollout line and the payload it produces:

```text
{"type":"response_item","payload":{"type":"custom_tool_call","name":"exec","input":"text(await tools.exec_command({cmd:\"git status -sb && gh pr ready 4746\",workdir:\"/home/me/dev/worktrees/agentihooks/ci-1\"}));"}}
```

```json
{
  "hook_event_name": "PreToolUse",
  "cwd": "/home/me/dev/agentihooks",
  "tool_name": "Bash",
  "tool_input": {
    "command": "git status -sb && gh pr ready 4746",
    "workdir": "/home/me/dev/worktrees/agentihooks/ci-1"
  }
}
```

The `one-push` gate and the prepush guard then join `cwd` with `workdir` (a
relative `workdir` resolves against `cwd`, `~` expands) and apply any `cd` or
`git -C` in the command on top. The lifecycle guard compares `workdir` after `~`
expansion with the worktree and scratch roots, so a relative `workdir` never
matches there.

No `workdir` is added, and the hooks fall back to the session's `cwd`, when:

- the payload already carries a `workdir`, which is kept as sent;
- the rollout cannot be found or read, or holds no `exec` program in its last
  1 MiB;
- no `exec_command` call in the newest program runs exactly the hook's command,
  or the matching calls name different folders, or one of them has none;
- any string value in the newest program cannot be decoded, even in a call
  that runs another command.

To see what the hook will read for a session, print the newest `exec` program
from its rollout:

```bash
SID='<session id>'
R=$(ls "${CODEX_HOME:-$HOME/.codex}"/sessions/*/*/*/rollout-*"$SID".jsonl)
tail -c 1048576 "$R" | jq -rR 'fromjson? | .payload
  | select(type == "object" and .type == "custom_tool_call" and .name == "exec")
  | .input' | tail -n 1
```

Set `SID` to the session id. Swarm Codex sessions run with their own
`CODEX_HOME`; use the session's value. When `CODEX_HOME` lists several folders
separated by commas, the hooks read only the first; put that one in the
command. The `cmd` and `workdir` strings printed there are JavaScript literals
with `\"` escapes; the normalizer compares and copies their decoded values.

Delivered in
[pull request 4804](https://github.com/the-cloud-clockwork/agentihooks/pull/4804);
[pull request 5676](https://github.com/the-cloud-clockwork/agentihooks/pull/5676)
added JSON quoted keys.

## §3 Feature-kind mapping

| row | Bundle kind | Codex behaviour |
|---|---|---|
| 14 | `skills` | global: copied into `~/.agents/skills` (open agent-skills standard dir, not under `.codex`). Repo scope is `<repo>/.agents/skills`, which the project bridge points at `.claude/skills` |
| 15 | `commands` | global: not installed; codex-cli 0.160.0 no longer reads `~/.codex/prompts` (live probe: `Unrecognized command '/prompts:<name>'`), and prompts an earlier install wrote are removed. Profile homes: hardlinked as skills, copied across disks (below) |
| 16 | `agents` | global: written as Codex custom agents `~/.codex/agents/<name>.toml` (`name`, `description`, body as `developer_instructions`), tracked by `~/.codex/agents/.agentihooks-manifest.json`; an operator's own file of the same name wins. A rendered profile home writes them under `agents/` the same way |
| 17 | `rules` (global) | no auto-loaded rules dir; compiled into `AGENTS.md` |
| 17a | hand-placed `~/.claude` entries | Claude Code loads every file in `~/.claude/rules`, `skills`, `commands` and `agents`, including ones no layer ships. Entries not in the managed-link ledger, under names no layer ships, reach codex too: rules compiled into `AGENTS.md` labelled `local`, skills copied into `~/.agents/skills`, commands copied as skills (manifest `.agentihooks-codex-local-commands.json`), agents written as custom agents |
| 18 | `rules` (repo) | no loader at all; agentihooks adds none, so a repo states what Codex must read in its `AGENTS.md` |

## §4 Target abstraction

`TargetAdapter` in `scripts/targets/__init__.py`: `home`, `write_settings`,
`install_features`, `install_persona`, `register_hooks_utils`, `register_mcp`,
`post_install_reconcile`, plus a `doctor()` convention.

`resolve_target()` precedence: `--target` flag → `AGENTIHOOKS_TARGET` env →
exactly-one-installed-target recall → interactive TTY prompt → non-interactive
multi-target warning + default → `DEFAULT_TARGET` (`claude`).

Target-neutral helpers live in
`scripts/targets/_common.py` — notably `build_persona()` and `write_persona()`,
so the identity preamble and the operator-tail preservation rules cannot drift
between targets.

## §5 Install surface

| Concern | Codex path |
|---|---|
| Config home | `~/.codex` (`CODEX_HOME` overrides; first entry of a comma list) |
| Settings | `~/.codex/config.toml`, managed keys only |
| Hooks | `~/.codex/hooks.json` + `~/.codex/agentihooks-hook.sh` |
| Persona | `~/.codex/AGENTS.md` |
| Skills | `~/.agents/skills/` (repo scope: `<repo>/.agents/skills`) |
| Project doc | `<repo>/AGENTS.md`, or `<repo>/CLAUDE.md` via `project_doc_fallback_filenames` |
| MCP | `[mcp_servers.*]` tables in `config.toml` |
| Transcript | `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` |

### Profile homes

`agentihooks select-profile NAME --agent codex` renders
`~/.agentihooks/profiles/NAME/codex/` and sets `CODEX_HOME` to it. The rendered
Claude profile is the source; the Codex home is links into it and back to the
operator home, and copies of its skills:

| Entry | Points at |
|---|---|
| `AGENTS.md` | `../claude/CLAUDE.md` (persona and rules) |
| `skills/<name>` | a copy of `../claude/skills/<name>` |
| `skills/<replacement>` | a copy of the Codex replacement of a Claude plugin the chain enables: the installed plugin's own skills, a skill fetched into `~/.agentihooks/codex-skills/`, or a chain layer's `.codex/skills/<name>`. A Claude skill of the same name wins over a plugin or fetched skill; a chain layer skill wins over both |
| `skills/<command>/SKILL.md` | hardlink to each Claude command with frontmatter, or a copy where the two lie on different disks, invoked as `$<command>`; a skill of the same name wins |
| `agents/<name>.toml` | generated: each `../claude/agents/<name>.md` with a description, as a Codex custom agent (`name`, `description`, and its body as `developer_instructions`); an agent with no string description, or a link whose source is gone, is left out. The Claude model and tool list stay out: a custom agent file cannot narrow the session's sandbox, so a read only agent such as the scouter stays read only by its instructions alone |
| `auth.json`, `sessions`, `history.jsonl`, `session_index.jsonl`, `hooks.json` | the operator `~/.codex` |
| `config.toml` | generated: the profile's native settings, `sqlite_home` = operator home, the operator's hook trust rekeyed to this home's `hooks.json`, the operator's `[mcp_servers]` limited to the profile's servers, and `~/.agents/skills` switched off |

Codex keys hook trust by the hooks file path and a content hash; the hash does
not depend on the path (codex-cli 0.160.0, live probe), so rekeyed trust holds.
The key also carries each hook's position (`hooks.json:session_start:0:0`), so a
moved group loses its trust and Codex stops at the hooks review screen before its
first turn. `init` writes the agentihooks group first in every event; tools that
append their own group, such as herdr, keep the positions the operator trusted.
A command reaches Codex as a hardlinked `SKILL.md`: codex-cli 0.160.0 skips a
symlinked `SKILL.md` and refuses one without `---` frontmatter (live probe). Where the
home lies on another disk than the command file, as on a hive, the render writes a copy
and writes it again once the command changed; every other link error stops it. The old `~/.codex/NAME.config.toml` files
are removed when their profile renders.

`config.toml` is written through a **tomlkit round-trip** so operator hand-edits
outside the managed key set survive every re-init — the TOML analogue of
`_preserve_personal_keys`. Managed values are recorded under
`[agentihooks.managed]`; a key that differs from that record was hand-edited and
is left alone with a warning, except `tui.status_line`, which every install writes.

**Permission translation.** `permissions.defaultMode: bypassPermissions` →
`approval_policy = "never"`, `sandbox_mode = "danger-full-access"`; anything else
→ `"on-request"` / `"workspace-write"`.

**Plugins.** Codex has no Claude plugins. A profile whose own chain layers enable
a plugin with no Codex replacement is Claude only, and the swarm never spawns it
on Codex; each replacement and the swarm rule are listed in
[the swarm pillar](../pillars/swarm.md#templates). The replacement paths are part
of the render stamp, so a fetch that adds one re-renders the home.

**Planner sandbox.** A swarm planner on Codex launches with
`-c permissions.planner={extends=":read-only", network={enabled=true}, filesystem={…}}`
and `-c default_permissions="planner"`. The filesystem grants write the ledger
folder, `~/.agentihooks/swarm`, `~/scratchpad`, the ledger exports folder, the
message outbox folder (`inbox-outbox` of the AgentiHooks home, created before the
launch), the launch checkout's git common dir, the worktree root (`WORKTREE_ROOT`, default
`~/dev/worktrees`) and the launch temp folder only. The checkout working tree stays
read only while `agentihooks ledger` (which locks a file in the ledger folder),
Redis calls, `wt.sh new`, temp files and messages queued during a store outage
succeed; `gh workflow run proofs.yml --ref <branch> -f proof=planner-sandbox` proves
the outbox under the real sandbox. The managed agentibrain server
carries `default_tools_approval_mode = "approve"`, so its tools answer under
approval `never`. This overrides the role's `sandbox_mode = "danger-full-access"`
for that launch only; every other role keeps it.

**Degrades.** Codex has no command-backed statusline (upstream openai/codex
#20140), so `tui.status_line` gets the closest built-in items and the `ah:`
profile line is emitted as a SessionStart banner instead.
The line is mandatory and stands once, in `profiles/_base/config.base.toml`: eleven
items in a fixed order, `used-tokens` (the session's cumulative total) included. A
list in a bundle, profile or role is ignored, and an install writes the line over
another list in `config.toml` and says so. To read it from any config, run
`python -m scripts.feature_checks.codex_status_line [config.toml ...]`; with no
file it reads the config of the current Codex home.

**Project bridge.** The [`project-rules` connector](connectors.md#the-examples) runs at
SessionStart (flag `PROJECT_BRIDGE_ENABLED`) and uses `hooks/context/project_bridge.py`.
It gives the session the repository's rules and project memory, again after a compaction.
It is the only part of agentihooks that writes **inside a repo**, and it writes
exactly two things: the symlink `<repo>/.agents/skills -> .claude/skills`, and a
`/.agents/` line in `<repo>/.git/info/exclude` (never `.gitignore`, which is
committed). An existing non-symlink at that path is left alone. The exclude goes
into the **common** git dir so a linked worktree writes where git reads.

**Context spilling.** Every handler in `hooks.json` carries
`additionalContextLimit: 0`. Unset, codex spills any `additionalContext` over
~2,500 tokens to disk and hands the model a preview plus recovery metadata —
which silently truncated every agentihooks injection larger than that.

**Project file ceiling.** `project_doc_max_bytes` (default 32 KiB) bounds the
instruction files of the repository, added together, and cuts what is over it.
The global `AGENTS.md` does not count toward it and always loads whole. An
install into `~/.codex` writes at least 65536 whatever the size of the persona;
that value keeps repository instructions of up to 64 KiB whole, so a short
persona is no reason to remove it. A limit you set there yourself stays, through
installs and an uninstall: `~/.codex/.agentihooks-managed.json` holds the number
an install wrote, or `null` for yours, and only a line that still holds the
recorded number is raised or removed. Delete your line to get the install's
limit back. A line an older install left without a record counts as the
install's when it equals what that install computed from `AGENTS.md`. A rendered
profile home that keeps doctrine on demand gets the raise only when its
`AGENTS.md` is over 32 KiB; without it, repository instructions over 32 KiB are
cut there. `agentihooks doctor --target codex` adds up the files Codex reads
from the repository root to the folder it runs in and reports them when they are
over the limit.

On a home that keeps doctrine on demand, one with a `doctrine` folder, the
doctor also proves three things and changes none of them:

| Failed line | What it means |
|---|---|
| `AGENTS.md is under 32768 bytes: <size>` | The start file is missing, empty or 32 KiB and more. Shorten the persona and install again. |
| `no project_doc_max_bytes in config.toml: <value>` | The file holds a limit. Your own line is kept by every install; delete it. |
| `every skill copy matches its record and none is a link: <names>` | Each name is a copy that was changed or is missing, or a link. Install again to restore a copy, and remove a link yourself. A passing line counts the recorded copies; `0 recorded` means nothing was compared, as in a rendered profile home. |

The skills are read where Codex reads them: `~/.agents/skills`, or `skills` in a
`CODEX_HOME` of its own.

## §6 Transcript format

Rollout JSONL. Top-level `type` is one of `session_meta`, `response_item`,
`event_msg`, `turn_context`, `world_state` — the discriminator
`detect_transcript_format()` uses.

`response_item` carries messages and tool calls; `event_msg` carries
`token_count` and `task_complete`. `task_complete` repeats the turn's last agent
message, so it is emitted as `turn_complete` **only** when the turn produced no
`assistant_text` — emitting both double-counts every turn.

Codex outputs carry **no error flag**, so `is_error` is always False and codex
sessions rely on the live PostToolUse recording path rather than transcript error
scanning.

## §7 MCP registration

`[mcp_servers.<name>]` tables in `config.toml`:

- stdio → `{command, args, env}`
- http → `{url, http_headers}`, codex infers the type from the url alone

**SSE is skipped with a warning** — codex has no SSE client. Expose a
streamable-HTTP endpoint and re-run init.

**Header placeholders.** Claude Code expands `${VAR}` in header values at connect
time; codex sends them **literally** (verified: gateway 401 on the raw
placeholder). `Authorization: Bearer ${VAR}` maps to codex's native
`bearer_token_env_var`; any other placeholder-bearing header is dropped with a
warning.

Every env and header value is scanned by `hooks.secrets.scan` before being
written to disk — a HARD FLOOR path.

**Pruning.** A server an earlier install wrote and the chain no longer ships is
removed at `post_install_reconcile`. Nothing is removed in a run where a
persisted profile did not resolve, and servers the operator added are never
recorded, so they stay. The name `agentibrain` leaves the record when the shared
server serves the brain, so one the operator adds later stays too.

**Manual sign-in.** With `_agentihooks.mcpManualSignIn = true` in a layer's
codex native settings, a remote HTTP server that carries no credential of its
own (no `bearer_token_env_var`, `env_http_headers` or `http_headers`, and not on
loopback) is written with `enabled = false`. Codex skips a disabled server at
startup, so it never fails with AuthRequired. The operator signs in with
`codex mcp login <name>` and turns the server on in one of two ways:
`enabled = true` in `config.toml`, which the next install keeps, or
`-c mcp_servers.<name>.enabled=true` for a single launch.

## §8 Known gaps

- **Hook trust** cannot be verified from outside codex — `doctor()` says so
  rather than implying a green check covers it.
- **Agents** carry no model or tool list: a custom agent file cannot narrow the session's sandbox (§3 row 16).
- **`Interrupt`** exists in codex's `HooksToml` schema and is not in
  `CODEX_HOOK_EVENTS`; it has no `hook_manager` handler today.
- **`PostCompact`** fires in codex-cli 0.160.0. It remains unregistered because
  the subsequent compact `SessionStart` restores swarm intent (§2.1).

### Inbox transport

Codex executions in a swarm made by `swarm create` take inbox work through the
supervised `codex app-server` (`codex-inbox-transport=app_server`); `legacy` keeps the
typed wake and the master's `wait --inbox` loop. `doctor` prints the default and
the rollback command. The setting, qualified versions, canary order and rollback
are in [Codex inbox transport](codex-inbox-transport.md).

## §9 Verification

```bash
agentihooks init --target codex
agentihooks doctor --target codex
./scripts/codex_smoke.sh              # live, against real `codex exec` turns
uv run python -m pytest tests/test_codex_target.py tests/test_codex_e2e.py tests/test_project_bridge.py
```

## §10 Evidence

| Claim | Established by |
|---|---|
| Automatic compaction events and master refocus | codex-cli 0.160.0, lowered `model_auto_compact_token_limit` scratch run; captured PreCompact → PostCompact → SessionStart compact; QA payload replay controls in `tests/context/test_swarm_refocus.py` |
| `PostCompact` unregistered, refocus once per compaction | codex-cli 0.160.0, 2026-10-07, dev 0a2fb970; Codex home registering exactly `CODEX_HOOK_EVENTS` through `python -m hooks` plus an observe-only `PostCompact` logger; worker on a swarm task, three native `compacted` records, three `PostCompact` firings with no handler, one refocus block on each compact `SessionStart` and four in the run |
| Hook events, `hooks.json` shape, content-hash trust | codex-cli 0.147.0, 2026-08-10; encoded in `CODEX_HOOK_EVENTS` and asserted by `tests/test_codex_target.py::TestHooksJson` |
| One-JSON-object stdout contract | reproduced pre-fix as a two-line stdout; regression-guarded by `tests/test_codex_e2e.py` |
| PreToolUse deny-only, no context channel | codex-cli 0.147.0; encoded in `hooks/targets/capabilities.py` |
| SSE unsupported | codex-cli 0.147.0; `register_mcp` skip branch |
| Header `${VAR}` sent literally | observed gateway 401 on the raw placeholder |
| `project_doc_max_bytes` bounds repository files only | codex-cli 0.162.0, 2026-12-25: `codex debug prompt-input` in a scratch `CODEX_HOME`. With no limit set, a 60,000 byte global `AGENTS.md` loaded whole while a 34,848 byte repository file stopped at 32,768, and two 20,000 byte files, repository root and subfolder, loaded 32,767 together; at 65536 all were whole. Same in the source of rust-v0.180.0: `core/src/agents_md.rs` spends the limit on project files, `codex-home/src/instructions/mod.rs` reads the global file with none. 0.147.0 loaded a 415 KB global `AGENTS.md` in full |
| Rollout path and record types | `codex_rollout_path()` + `tests/fixtures/codex_rollout_sample.jsonl` |
| Hook-boundary tool names and arg shapes | codex-cli 0.154.0, 2026-09-11: an isolated `CODEX_HOME` whose `hooks.json` captured raw stdin over one `codex exec` turn — `Bash` + `{"command": "<string>"}` for the shell tool, `apply_patch` + the patch body in `command` |
| `additionalContextLimit` default of ~2,500 tokens | codex's published `config-schema.json`, `$defs.HookHandlerConfig` |
| `project_doc_fallback_filenames` loading a repo CLAUDE.md | `codex -c 'project_doc_fallback_filenames=["CLAUDE.md"]' debug prompt-input` in tcc-qitp: instructions block 36,998 → 77,358 chars |
| Repo skill root `<repo>/.agents/skills` | 0.154.0 binary strings ("failed to stat repo skills root" beside ".agents"); global roots confirmed live via `debug prompt-input` |
| `~/.codex/agents/*.toml` loaded as spawnable roles | codex-cli 0.171.0, 2026-11-23: a scratch `CODEX_HOME` holding only `config.toml` and `agents/probe-scout.toml`; `codex exec` listed the roles `probe-scout`, `default`, `explorer`, `worker` |
| `enabled = false` skips an MCP server at startup | codex-cli 0.171.0, 2026-11-23: one `codex exec` with `-c mcp_servers.<name>.enabled=false` for nine OAuth servers and `enabled=true` for pagerduty logged AuthRequired for pagerduty alone; codex-rs `config/src/mcp_types.rs`: "When `false`, Codex skips initializing this MCP server" |
| What Claude loads that codex did not | a real tcc-qitp session transcript: one `instructions` attachment, 37 files, 252,291 bytes, every rule body inline |
| Everything in §3–§5 not listed above | code-derived from `scripts/targets/codex_target.py` during this reconstruction; not re-verified against a codex binary |

## Native settings authoring (v2.3+)

Profiles author codex settings in codex's own TOML at
`<profile>/.codex/config.overrides.toml`, merged over
`profiles/_base/config.base.toml`. Nothing is translated from Claude settings
any more — the previous design could carry only `permissions.defaultMode` and
hardcoded the rest in Python, so `model_reasoning_effort` and every other
codex-native key were unreachable from a bundle.

Merge discipline: each top-level key is applied under the
`[agentihooks.managed]` record, so a value the operator hand-edited since our
last write is left alone. Nested tables (`tui`, `features`, …) merge key by key
rather than being replaced wholesale — `config.toml` is a shared operator file
and replacing a table would silently drop settings we never wrote.
`features.hooks = true` is re-applied as a floor after the merge: the hook layer
is the entire guardrail surface and is never left off.
`tui.status_line` is the one managed key an install also writes over a hand edit.

`[mcp_servers.*]` is not written from this file; MCP continues through
`register_mcp`.

### Official schema — prefer it over prose

OpenAI publishes the serde-generated JSON Schema for `ConfigToml`:

```
https://developers.openai.com/codex/config-schema.json
```

Put `#:schema https://developers.openai.com/codex/config-schema.json` at the top
of a config.toml for editor completion. Because it is generated from the Rust
struct it cannot drift the way hand-written docs can, so it is the authority
when the two disagree. `codex --strict-config <cmd>` errors on any key the
installed binary does not recognise — a cheap CI check for a hand-authored file
against an exact version.

### Posture keys worth stating explicitly

| key | values |
|---|---|
| `approval_policy` | `untrusted`, `on-request`, `never`, or a `granular` table |
| `sandbox_mode` | `read-only`, `workspace-write`, `danger-full-access` |
| `model_reasoning_effort` | `minimal`, `low`, `medium`, `high`, `xhigh` |

`sandbox_workspace_write.{writable_roots,network_access}` refine
`workspace-write`. The base ships the safe pairing
(`on-request` / `workspace-write`); a profile wanting autonomy states
`never` / `danger-full-access` itself rather than having it inferred.

### Credential protection

codex has no path-rule permission mechanism, so the Claude `permissions.deny`
rules have no faithful codex equivalent and are deliberately NOT approximated
here — a rule that reads as protection it does not provide is worse than none.
Credential-read protection comes from the shared hook layer
(`hooks/context/credential_guard.py`), which runs on every target.

### Machine-managed — never hand-write

`[hooks.state]` (hook trust hashes), `tui.model_availability_nux.*`, and
`[projects.<path>].trust_level` are written by codex itself.
