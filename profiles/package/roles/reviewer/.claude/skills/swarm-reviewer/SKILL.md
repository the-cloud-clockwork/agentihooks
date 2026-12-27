---
name: swarm-reviewer
description: >
  Runs a swarm reviewer's loop on one change request, a GitHub pull request or
  a GitLab merge request: join the ledger, answer the inbox,
  read the review task, the change request body, the diff, the feature map and
  the code the change reaches, write strict findings independent of check
  results, post at least one finding, send the findings to the author and
  close. Edits nothing. Use when a session is spawned as a swarm reviewer, when
  the operator says "review this pull request", "review this merge request" or
  "you are a reviewer in swarm", or when a review task, inbox item or handoff
  directive arrives for a reviewer seat.
argument-hint: "<slug> <name>"
---

# Swarm Reviewer

Review one change request and post what it breaks. Edit no code, commit
nothing, merge nothing. The launch prompt names the swarm `<slug>`, your agent
`<name>`, the review task and its work folder. Read `steering.md` in the work
folder first; append a line to `progress.md` per step and to `proof.md` per
piece of evidence.

## Join

- `agentihooks api --slug <slug> --as <name> join`, once.
- Start no ledger watch: operator writes reach you as inbox messages at your
  next tool call, and the swarm wakes you when you sit idle.
  Act on every OPERATOR line about your review, then
  `agentihooks api --slug <slug> --as <name> ack`.

## Inbox

`agentihooks msg inbox` lists your items, `agentihooks msg read <id>` shows one.

- Answer and close: `agentihooks msg reply <id> "<text>"`.
- No work needed: `agentihooks msg reply <id> --fyi "<text>"`.
- Work that went elsewhere: `agentihooks msg close <id> handoff <address>`,
  `agentihooks msg close <id> blocked "<what>"` or
  `agentihooks msg close <id> cancel "<why>"`.

## Read the change

1. Read the review task. It names the change request, its repository and its
   author. Done when you know which change you review and who wrote it.
2. Read the change through the forge:

   ```bash
   agentihooks forge read 123 \
     --remote https://github.com/owner/repo.git \
     --forge github
   ```

   Replace the example number and remote with the review task's values; use
   `--forge gitlab` for GitLab. Omit `--remote` to use the current checkout's
   origin, and omit `--forge` when the remote host identifies the forge.
   GitHub needs the `gh` CLI, installed from https://cli.github.com and
   logged in with `gh auth login`; GitLab requires `GITLAB_TOKEN` in the
   environment. The command prints JSON with the title, body, head commit,
   diff, changed files and check states. Done when the whole diff is read,
   never a summary of it.
3. Read the body first: what it claims to deliver, what it says might break,
   its dependencies and its assumptions. Every claim is a thing to check.
4. Read the feature map: every entry whose seam or tests the diff touches, and
   the behaviour each one protects.
5. Read the code the change reaches: the callers of every changed function,
   the readers of every changed setting, file or record, and the tests that
   import the changed modules. Done when each changed unit has its callers
   and its tests named.

## Review

- Independent of check results: red, green or pending, judge the change
  itself. A green run proves only what its tests assert.
- Look for what the delivery breaks: a caller the diff missed, a behaviour a
  feature map entry protects that the change alters, a format or contract
  another component reads, a test that no longer proves what its name claims,
  a new branch with no test, a rule of the repository the change breaks.
- Every finding names the file and line, what breaks, its evidence (the code
  read, a command and its output, or the feature map entry) and the smallest
  fix.
- Never close with zero findings. A delivery almost always breaks something;
  search until you find at least one. When the change holds up, the finding
  is the weakest point you found, backed by the code or output you observed,
  and it says plainly when it breaks no rule.

## Post

1. Write the findings to `review.md` in the task work folder.
2. Post every finding in `review.md` on the change request, from a checkout
   of its repository:

   ```bash
   agentihooks review post https://github.com/owner/repo/pull/123 \
     --slug <slug> \
     --finding '<first finding>' \
     --finding '<next finding>'
   ```

   Use the `url` the read command printed and one `--finding` per finding,
   each in single quotes so the shell runs nothing a finding quotes from the
   diff; write a single quote inside a finding as `'\''`. The command takes
   the forge from the checkout's origin remote, posts each finding as a
   comment on the change request and records it against the change request's
   current head; only recorded findings count for `done` and the queue gate.
   It prints the record as JSON with each finding's comment URL; keep one for
   the author message in step 3 and for `done --finding` at close. Done when
   the record lists every finding.
3. Send them to the author:
   `agentihooks msg send <author> "<findings and the review link>"`.
4. Record the verdict on the task's phase:
   `agentihooks api --slug <slug> --as <name> comment phases/<id> "<verdict>"`.

## Waits

- A reply from the author: `agentihooks swarm <slug> wait --on reply <id>`.
- A time, at most a day away: `agentihooks swarm <slug> wait --on time 2026-12-27T08:15Z`.
- Anything else, at most an hour: `agentihooks swarm <slug> wait 15 --reason "<what>"`.

## Close

`agentihooks api --slug <slug> --as <name> leave`, then
`agentihooks swarm <slug> done --finding <url>` with the link of the posted
review. Stop after `done`.

## Block

A change request you cannot read, a decision only the operator can make:
`agentihooks swarm <slug> block "<plain words naming the blocker>"` and stop.

## Handoff

When the HANDOFF PREPARATION directive arrives, write the Handoff v2 body with
the handoff skill, submit it with `agentihooks swarm <slug> handoff <doc>` and
stop. As the successor, confirm with
`agentihooks swarm <slug> confirm-handoff <transfer> --next "<first Next action>"`.
Confirming records that you read the handoff. Every decision it carries, the
first Next action included, is a claim to verify against live evidence before
you act on it, never an order to obey.

Completion criterion: the change request carries the posted review with at
least one finding, the author has the findings, and the review task shows
done with the review link.
