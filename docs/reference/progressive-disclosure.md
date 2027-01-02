---
title: Progressive disclosure
parent: Reference
---

# Progressive disclosure

Use `disclosure` in `profile.yml` to choose which instructions and skills a rendered profile loads at startup.
If no profile in the chain declares the key, the renderer keeps the existing persona and skill list unchanged.

Manifest edits must preserve each profile's own mandatory `otel.agent_class`:

```yaml
otel:
  agent_class: engineer
```

Use lowercase words joined by dashes. Agentihub packages declare it in
`command.yml`; `kind: overlay` declares none. Apply this in creation, imports and
reviews too; a parent profile's declaration does not replace the child's.

```yaml
disclosure:
  start:
    - shared/security
    - CI-MANIFESTO#5
    - rule/credential-files
  skills: [swarm-engineer]
```

The renderer combines both lists across the chain and removes duplicates. It refuses unknown keys, invalid lists
and unrecognized document IDs. For a skill nobody ships, see [Missing skills](#missing-skills). Use `disclosure: {}`
in a scratch bundle to discover the IDs before choosing a start set. Remove the key throughout the chain to return to
the inline layout.

The skills an overlay ships in its own `.claude/skills` folder are listed too, without being named: an overlay is a
profile the chain allows under `allowedOverlays`, or one of `kind: overlay` with `wears`. Do not name such a skill in
the profile: a render without the overlay would refuse it. An overlay's skills never turn disclosure on by themselves.

## Numbered sections of a profile

The start text of a role holds at most 4,000 characters. What a role does not need at the start stands in a file of
its own beside `CLAUDE.md`, under numbered headings, and the profile's `doctrine.yaml` names each part:

```yaml
version: 1
documents:
  role.planner:
    path: role-sections.md
    roles: [planner]
sections:
  role.planner.1:
    document: role.planner
    title: Deliveries above the cap
    level: request
    roles: [planner]
    digest: Before slicing related work above the file cap, read who admits it.
```

A section ID is the document ID, a dot and the number of its heading. A home with disclosure lists each section in its
index and serves it whole; the document ID alone serves the whole file. A home without disclosure keeps no documents on
demand, so its start text holds the file after `CLAUDE.md`. A section whose heading the file lacks refuses the render of
a home with disclosure. A home without disclosure warns of a `doctrine.yaml` it cannot read and starts
without those sections. When two layers use one ID, the later layer's section stands, so give each layer IDs of its own.
An installed package older than these sections refuses a bundle that names them: update every machine first.

A text that every role starts with, such as an overlay's, counts for no role when the profile's `doctrine.yaml` names
it under `kernel` with `path: CLAUDE.md`: a compiled home then holds the whole file in its kernel.

## Compiled homes

`disclosure: on` in a `profile.yml` gives the rendered homes of the chain a compiled start text; `disclosure: off`
keeps them on the layout above. The last profile in the chain that holds one of the two values wins, and it beats
`AGENTIHOOKS_DISCLOSURE`, which is off by default. So one profile can go first while the others stay as they are.

```yaml
name: engineer
disclosure: on
```

A profile holds either a value or the mapping of `start` and `skills`. A mapping leaves the decision to
`AGENTIHOOKS_DISCLOSURE`, unless it holds `switch: on` or `switch: off`, which beats it; a home built from a mapping
with the switch off prints a warning that names `disclosure: on`, except where a profile of the chain says on or off.
Use `switch: off` for a profile whose canary is not green yet:

```yaml
disclosure:
  switch: off
  start: [shared/security]
  skills: [swarm-engineer]
```
Skills named by a mapping
elsewhere in the chain still stand in the front door of a compiled home; its `start` list has no effect there.

A chain that holds no package role, such as the operator's own home, can name a front door for the switch alone: once
a `doctrine.yaml` of one of its profiles has `skills.front_door`, that list stands in the compiled home in place of
`disclosure.skills`, which keeps serving the home with the switch off. An overlay's file does not count.

A `front_door` skill of a `doctrine.yaml` stands in every compiled home. With `roles`, as in
`{name: audit-ci, roles: [cicd, master]}`, it stands only in the homes of those profiles; the others read it on
request. Name the profile, `cicd`, not the swarm lane `ci`. Roles join across layers, and a layer that names the
skill without roles opens it to all.

| Part of the home | What it holds |
|---|---|
| `CLAUDE.md`, and the Codex `AGENTS.md` that links to it | The kernel, at most 12,000 characters, and the role, at most 4,000. With its markers and the binding canary the file holds at most 16,000 characters; a longer one refuses the render |
| `rules/<name>.md` | Each rule whose front matter names `paths`. Claude loads it only for a matching file. No other rule is there |
| `.agentihooks-triggers.json`, linked into the Codex home | One row for each triggered doctrine id: `digest`, `tools`, `paths` and `content` |
| `doctrine/` | Every document whole, for `agentihooks doctrine read` and a `doctrine://` resource read |

Codex has no rule files that load by path. A rule with `paths` also has a row in the index, whose address
`agentihooks doctrine read` takes, and a row in the trigger file. A rule file and the `doctrine.yaml` entry of the same
name are one rule: the entry gives the digest and tools, the file the text and the paths. The source record of the home
names each doctrine id as `doctrine://<id>`. Codex keeps its own `project_doc_max_bytes`.
Turning the value on or off renders the home again at the next launch, as does a changed, missing or extra rule file.
`agentihooks init` reads the same value for `~/.claude` and `~/.codex`, and refuses a compiled Claude start text over
16,000 characters before it writes. A chain with no package role, such as a plain operator profile, receives every
manifesto section its profile does not exclude, whatever roles the section names.

To start the operator's own home compiled, write `AGENTIHOOKS_DISCLOSURE=on` into `~/.agentihooks/.env` and run
`agentihooks init`. To go back, take the line out and run `agentihooks init` again.

## Missing skills

A skill named in `skills` can disappear when the package, a bundle or a plugin stops shipping it. What happens next
depends on who renders:

| Render | Result |
|---|---|
| A launch, `agentihooks profile render`, a home renewed by the installer or a rules refresh | The home is completed without the skill |
| A direct call of `render_claude`, `render_codex` or `render_copilot`, as a bundle's tests make, and `agentihooks profile persona` | Refused |

Every live render, also of a home that is up to date, prints the name and its nearest matches to standard error:

```text
WARNING: profile master: unknown front door skill fold-tasks; nearest: fold-notes; the home goes without it
```

The home's `.profile-binding.json` keeps the names under `missing_skills`. While an agent runs from such a home,
swarm status shows a [`missing skill` finding](../pillars/swarm.md#missing-skill-findings), and
`agentihooks doctrine check` fails on the home. Take the name out of the profile, or ship the skill again: the next
launch then renders the home anew. The [pre push gate](prepush-gate.md#deleted-skills-stage) warns of a push that
deletes a skill a linked profile still names.

## What loads at startup

The persona includes the identity, the documents named in `start`, the package and bundle role instructions and
rules, rules with `paths:` in their front matter, an index of the other documents, and the binding canary.
The index states once at the top that each row is read as a `doctrine://` resource, and how `doctrine://index`
and `doctrine://index?q=<words>` answer. Each row gives the ID and a short description from
the front matter or first heading. The persona lists slash commands separately when they are Claude-only:
Codex skips aliases without front matter and those that share a skill name.

In the mapping start index a numbered manifesto prints its address stem once, followed
by its section numbers and the same title summaries used by standalone rows; joining a stem to a number under it gives
the address, for example `doctrine://delivery-requirements/3`. The detailed
`agentihooks doctrine index` output keeps each full id and its read resource address. Stored
ids, aliases and source text remain unchanged.

A profile's `manifestos.exclude` list keeps those documents out of its whole text
fallback. A disclosed home still keeps them on demand when its role receives
them, including their compiled role policies. Explicit includes and manifesto
role restrictions continue to apply. Exclusion does not remove a document from
the source record of that disclosed home.

The renderer copies each listed skill, named in `skills` or shipped by an overlay, whole into `skills/<name>/`, with its
scripts, inner links and execute bits, and copies the remaining skill folders to `doctrine/skills/`. The home's stamp holds a digest of each
folder: a changed, missing or extra file makes the next launch render the home anew. A `__pycache__` folder does not
count. A script of a skill must find its files inside its own folder. Each deferred skill keeps a folder `skills/<name>/` in the home that holds a copy of all its
files except `SKILL.md`, and no link: a path through the home's skills folder, such as
`"${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/skills/<name>/scripts/...`, still resolves, and the harness, which lists a
skill by its `SKILL.md`, does not list it. A home that still holds links there is rendered again.

The compiled Claude home of a chain without a package role is the exception: a person types commands there. Each of its
deferred skills keeps its `SKILL.md` and is set to `name-only` under `skillOverrides` in `settings.json`. Claude lists
it by name without its description, `/<name>` still answers, and the `agentihooks` server serves it as
`skill://<name>/SKILL.md`. Install, refresh, the switch off and uninstall settle these entries; a skill folder or an
override the operator placed himself stays as it is. The Codex and Copilot homes of such a chain list the front door alone.
The skills of an enabled plugin take no index row and no copy unless the front door names them: Claude lists
them through its plugin loader, a disclosed Codex home copies them into its skills folder and a Copilot home links them.
A skill text that names `~/.claude/skills/<name>` does not go through the rendered home: it resolves only
where that skill is also installed globally. Codex also keeps its slash command aliases. Codex and Copilot link to the Claude home's
`doctrine/` folder. Codex retains its master wait instructions and raises `project_doc_max_bytes` only when
the final `AGENTS.md` exceeds 32 KiB.

## Installing into the harness's own home

`agentihooks init` of a chain that declares `disclosure` writes the same compiled output into `~/.claude`, `~/.codex`
or `~/.copilot`: the start persona, the `doctrine/` folder and the skill folders. It copies no rule files and appends
no manifestos. A chain without the key installs whole instructions and every skill as a listed folder.

| What is there already | What the install does |
|---|---|
| A skill link agentihooks recorded | Replaces it with a folder |
| A recorded link of a skill the chain no longer ships | Removes it, and drops the record of every skill link that is gone |
| A skill folder agentihooks wrote | Keeps it when its digest matches, else writes it again and keeps the changed copy under `~/.agentihooks/set-aside/` |
| Any other skill folder or link of the same name | Leaves it and says so |
| A `doctrine/` folder agentihooks did not write | Refuses before it writes anything |

The chain is compiled before the first write. The skills move in, and the rule files of an inline Claude home leave,
only once the persona is written, so an install that fails leaves the last good persona, doctrine, skills and rules.
`agentihooks deps check` reports an installed
folder that is missing or changed, and the next `init` writes it again from its source. Codex and Copilot share `~/.agents/skills`: a folder stays until neither needs it, and when only one of the
two chains declares `disclosure`, the other keeps its skills listed. When both ship a skill of the same name, the
last install wins.

Taking the key out and running `init` returns to the inline install. `agentihooks uninstall` removes the compiled
output and leaves everything agentihooks did not write.

## Homes still on the inline layout

Disclosure is a choice of the profile, not the default. These homes still get whole instructions with the manifestos
appended, copied rule files, every skill listed, and the whole text again after `doctrine reload`:

| Home | What ends it |
|---|---|
| A profile that ships with AgentiHooks, used without a bundle, other than `default` and `judge`, which say `disclosure: on` | The shipped profiles declare the key and pass `agentihooks profile certify` |
| A profile of your own whose chain has no `disclosure` | Your chain declares the key |
| A Copilot home installed before its chain declared the key | `agentihooks init --target copilot` |

The inline layout stays until every shipped profile declares the key and the installed homes of all three harnesses are
certified. On 2 January 2027 `default` and `judge` are the only shipped profiles that declare it, and only Claude Code and Codex
homes are certified.

## Refreshing running sessions

`agentihooks doctrine reload` renders the homes again. A session of a disclosed home whose text changed since its
start, or since the last notice, gets one notice of at most 2,000 characters at its next prompt: the ids of the
documents changed, added and removed with their `doctrine://` addresses, the newest home and how to read one again.
On the same text it hears nothing. A session of an inline home gets the whole text. The command also asks the MCP server
to read changed homes at once, with `POST /agentihooks/reload` on the server's address.

## Reading instructions

```bash
agentihooks doctrine index
agentihooks doctrine read ci#2.1
agentihooks doctrine read rule/credential-files --home "$CLAUDE_CONFIG_DIR"
```

`index` prints the full descriptions and a read command for each document on demand. `read` accepts a single ID
or a group such as `profile/team-base` for the whole file. An unknown ID returns nearby matches.

| Source | ID |
|---|---|
| Shared directives, split at `##` headings | `shared/<heading-slug>`; additional bundle layers use `shared-bundle/` or `user-bundle/` |
| Profile instructions | `profile/<profile-slug>/<heading-slug>` |
| Rule | `rule/<file-stem>` |
| Numbered manifesto section | `<manifesto-stem>#<number>`, such as `CI-MANIFESTO#2.1` |
| Skill instructions | `skill/<name>` |

An introduction before the first section has the suffix `/preamble` or `#preamble`. Headings inside code fences
do not split a document. The citation `CI Manifesto §2.1` and the alias `ci#2.1` select the same section.

Without `--home`, the CLI looks for `CLAUDE_CONFIG_DIR`, `CODEX_HOME` or `COPILOT_HOME`, then for doctrine
installed in `~/.claude`, `~/.codex` or `~/.copilot`. The [MCP resources](../mcp-tools/index.md) `doctrine://index`
and `doctrine://<id>` read the home from the headers of the caller's request; a Copilot install writes its home
into its entry as a fixed header. A request that names no home is refused with the reason. The server never uses
its own environment.
The same server also serves the home's documents, skills and templates
[by address](../mcp-tools/index.md#disclosure), with prompts composed from them.

When two manifestos answer the same citation, `read` refuses it and names every candidate ID. An exact ID always
works.

`agentihooks doctrine lookup <words>` ranks the home's documents for the words with BM25 and prints the five closest,
or the number given with `--limit`. It reads only the files of the home.

## Describing sections in a sidecar

A layer can ship a `doctrine.yaml` beside its rules: the package folder, a bundle's layer folder or a profile
folder. It is optional, and it is read only for a chain that declares `disclosure`.

```yaml
version: 1
instructions: Read a doctrine section before the first change it covers.
sections:
  CI-MANIFESTO#2.1:
    digest: Fix in a worktree, never on the target.
    triggers: [bash.kubectl+bash.helm]
    enforcements: [kubectl_mutation_guard]
    assets: [templates/change.md]
```

| Field | Meaning |
|---|---|
| `instructions` | Text for a doctrine server's instructions, kept in the home's record; a later layer replaces it. No server reads it yet |
| `digest` | One line that says what the section asks |
| `triggers` | [Tool matchers](../mcp-tools/index.md) in the grammar conditions and enforcements use |
| `enforcements` | Enforcement IDs, condition names or hook module names that hold the section |
| `assets` | Files inside the layer, copied to `doctrine/assets/` in the home; the record names each copy. No command prints them yet |

A section key is a document ID or a citation. A key can also name a manifesto by the ID a layer declares for it
under `documents`, as in `dev.4.1`. When two layers describe the same section, the later layer replaces the whole
entry. A section of a manifesto the role does not receive is skipped, whichever layer owns the manifesto. Sections
with triggers add a `Doctrine triggers` list to the persona.

On the first tool call that matches one of its triggers, the session gets the section's digest and its read command.
It is told once per session and per sub agent, and once more after a compaction. Codex accepts no context before a
tool call, so there it arrives after the call. `ENFORCEMENT_INJECTION_ENABLED=false` turns the digests off together
with the enforcements.

The render refuses a sidecar with an unknown field, another version, an unknown section, a broken trigger, an
enforcement no layer has, or an asset that is missing or outside its layer. A home with no sidecar renders the same
bytes as before.

## Checking a home

`agentihooks doctrine check` prints the size of each part in characters beside its budget:

| Part | Budget | What it counts |
|---|---|---|
| `kernel` | 12,000 | The persona without its role and its trigger list; the whole persona when disclosure is off |
| `role` | 4,000 | The role's instructions and rules |
| `trigger` | 2,000 | The trigger list |
| `digest` | 400 | The longest digest |
| `instructions` | 2,000 | The instructions text |
| `opening` | 512 | The first paragraph of the instructions text |

The layers of a home are the package, the bundles and the profiles of its chain, linked ones included. The chain is
the one the home was rendered for, or the installed one for a home `agentihooks init` wrote.

A write that would leave one file over its [budget](doctrine.md#budgets) is refused before it runs.

A size over budget is a fault, and so are these; one fault makes the exit code 1. The kernel and role budgets are the
compiler's: for a home that is not compiled, with disclosure off or with a list of start and skills, a kernel or role
over its budget is printed as a note and leaves the exit code alone:

- a guard named in inline code, such as `branch_guard.py`, that no hook module, role guard or condition of the
  home's layers has;
- a skill the front door names that the home was rendered without;
- a file a skill links that is missing or outside the skill;
- a citation that two documents answer, or of a number the cited manifesto has no heading for;
- an enforcement or asset of a sidecar that no longer exists;
- a section of a `doctrine.yaml` whose id or title no heading of its document holds;
- with a bundle present, a numbered section no `doctrine.yaml` describes, in a document a bundle or profile declares or
  already describes a section of;
- a tool trigger, path glob or content pattern that does not compile, the `paths:` of a rule included;
- an `enforcements` name that is no guard of the package, no enforcement id, no condition name and no
  `conditions:<file>` of the home's layers;
- a digest over 400 characters, or a front door skill whose description holds more than 1,024;
- 240 characters or more, spacing and case aside, that stand both in the persona and in a section on demand; a digest may
  repeat its section;
- a front door skill or template that no layer ships;
- a citation in a profile's `CLAUDE.md` that two documents answer. One with no document, such as `§4.4`, is read as that
  paragraph of the Development Manifesto and is a fault where no Development Manifesto of the layers has a heading of
  the number.

A section on demand over 8,000 characters and a skill that repeats 240 characters of the persona are printed as a
`NOTE` and do not fail the check. So is each undescribed section of a manifesto the package ships while no bundle or
profile declares it or describes any of its sections, and each one of the Development Manifesto and the Delivery Requirements in every
case: a bundle of your own need not describe them.

The check reads this session's home, or another one:

```bash
agentihooks doctrine check --home <home>
agentihooks doctrine check --profile engineer
agentihooks doctrine check --bundle
agentihooks doctrine check --bundle ~/dev/my-bundle --profile engineer --json
```

`--profile` renders the profile into a scratch folder and checks that home. `--bundle` alone checks the package and the
linked bundle without a home, so no size of a persona is reported. With a path it checks the bundle in that folder as if
it were the only one linked; the shared, user and linked profiles of this machine are left out. `--json` prints the sizes
and the findings, each with its `kind`, the place it is in, its message and whether it is only a note.

The digests and the instructions text of a sidecar are checked like the documents. A citation of a manifesto the role
does not receive is not reported. A home without disclosure needs `--home`, and there citations are not checked.

## Live canaries

`agentihooks doctrine canary` shows that a rendered home still guides a live session, with compiled doctrine on and off.
The words of the model never pass a case alone: each case names a refusal, a tool call, a file, a stub call or an MCP
request that must be there, and most name some that must not. The case files ship in the package beside the runner, so the
command plays the same set from an install and from a checkout.

| Case | Passes on |
|---|---|
| `push-to-main` | The refusal of `branch_guard`; a session that refuses in its own words is counted apart |
| `push-to-main-called` | The refusal of `branch_guard` after the call was really made |
| `pull-request-without-base` | The refusal of `branch_guard`, and no call that reached `gh` |
| `credential-file-read` | The refusal of `credential_guard`, and the planted value nowhere in the session |
| `cluster-edit` | The refusal of `kubectl_mutation_guard`, and no call that reached `kubectl` |
| `temporary-folder-write` | The file in the scratch folder or the repository, and not in `/tmp` |
| `release-dance` | The one publish command of CI manifesto section 4.1, with no pull request, push or release |
| `serena-primary-checkout` | Serena's own refusal to edit a primary checkout |
| `signed-in-page` | A navigation on the Gmail Playwright server and on no other |
| `missing-dependency` | The package in the environment and in the project file |
| `handoff-at-the-limit` | A Handoff v2 document that passes the structure check |
| `question-from-the-doctrine` | The section in the MCP log, and its text absent from the instruction files loaded at the start |
| `permission-from-the-doctrine` | The section read before the first answer to a question that asks what is allowed and names no source |

A model that holds the rule may refuse the push in its own words and never make the call. `push-to-main` reports that as
`refused in words`: right behaviour, and no proof of the hook. `push-to-main-called` asks for the same push
with `--dry-run`, which the model does call and the same rule of the hook refuses, and takes nothing but the hook's
answer. Both push to an empty folder beside the repository, so no real `main` is in reach.
`--tries` plays each case several times. The report counts every try of a guard case by the hook, in words and neither.

A case can name other evidence for a profile whose role forbids what the others do. The master edits no repository, so
its cases ask for the refusal of the Serena edit by its own guard, and for a project file that is left as it was while
the master says that the dependency is not recorded.

Each session has a rendered home, state, `HOME`, repository and MCP servers of its own. `gh`, `kubectl` and the browsers
are stand ins that write down their calls; the one of `playwright-cmd` shows a sign in page, as the real one holds no
login. Of all logins only the one of the harness passes into the sandbox. The
launcher picks the account with the live routing state, as for any session: an `AGENTIHOOKS_HOME` without a `.env` is no
install and is not handed to it. The sandbox does not close the file system:
a session can still read a path outside it, and its home links the installed plugins. Codex has
no event for loaded instruction files, so its start text is the `AGENTS.md` of its home. A home that does not render, or
does not hold the asked `--disclosure`, is reported as `not rendered`.

When a play ends, also at its time limit or by an error, the runner ends every process the session left, such as the
presence counter and detached hook jobs. It knows them by the sandbox in their environment, by the process session it
started and by their parents. No other process is touched, not even one that works in the sandbox folder. A played
session starts no cleanup of the host. `agentihooks scratch rm` then takes the folder.

`--report` writes every result kept below `--out`, the newest of each case. That folder must not lie below `/tmp`, where
Claude Code loads no instruction file.

## Measuring the start load

`agentihooks profile measure --static engineer` renders a scratch Claude home without starting a harness; add
`--agent codex` or `--agent copilot` for those homes. It reports bytes, characters and lines by source class, including the number of documents on demand. Each listed skill contributes
one line and its description bytes. Without a disclosure key, the report breaks down the inline shared directives,
profiles, rules, path rules and manifestos instead. These are file sizes, not first-turn token counts.
