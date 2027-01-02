---
name: quick-swarm-handoff
description: "Hands a quick swarm seat to its successor in the same pane. Use when the operator says \"hand off this quick seat\", or on HANDOFF PREPARATION or CONTEXT RECYCLE."
---

# Quick Swarm Handoff

The quick swarm block names your seat folder. Everything goes there.

1. Write the handoff to the seat's handoff file named in the quick swarm block,
   in Handoff v2 form: the line `# Handoff v2`, then Intent, Done, Stopped at,
   Decisions and promises, Next and Read first, each once and in that order,
   None under an empty heading, and `<!-- handoff complete -->` last. Every Done
   bullet carries evidence or the word hypothesis. Read first lists addresses:
   a GitHub issue or pull request link, or `seat:<seat>` for a seat folder of
   this quick swarm. No file paths, line numbers or credential values in the
   body. Done when the file holds the document.

2. Put any lesson every later occupant of the seat needs into the seat's
   learned file, with the reason it holds.

3. Tick the plan's finished stages so the successor sees where the plan stands.

4. Submit:

   `agentihooks quick handoff --reason recycle` on HANDOFF PREPARATION or CONTEXT RECYCLE;
   plain `agentihooks quick handoff` for any other reason (quota, his own word, a seat's
   retirement). Only a handoff given `--reason recycle` is ever withdrawn by code once your
   own session really compacts.

   It checks that the successor can start, then the document, and marks the
   seat pending. A refusal names what to fix and leaves this session open; fix
   it and run the command again. When the reason is outside your reach, report
   it to the operator, or to the master from an engineer seat. Done when it
   prints that the handoff was accepted.

   From the master seat it can print that the handoff is accepted and held:
   the operator typed to you in the last 300 seconds, or your answer to him is
   not finished. Stay, answer him and do not run the command again. The
   handoff completes itself once he has been quiet that long.

5. Stop. At your next stop this session ends with its pane kept, and the
   successor opens in the same pane with the seat's seed and your handoff as
   its opening prompt. If it does not, the pane shows the reason and the command
   that starts it, and it is tried again after 1, 2, 4 and 8 minutes, then by
   each hourly quick tick round.

   A master's Session Root Cron ends with this session. The successor sets it
   again as one of its first five things, and it is told to at its start. The
   reminders you added with `agentihooks quick root-cron add "<reminder>"` stay
   in the quick folder and follow its firings, so they need no line in your
   handoff.
