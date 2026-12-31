---
name: quick-swarm-init
description: "Starts a quick swarm in the current herdr tab, this session as master. Use when the operator says \"start a quick swarm\" or \"quick swarm\"."
argument-hint: "[--agents N] [--harness claude|codex|program|list] [--auth routed|default|named:reference|list] [--command JSON] [--engineer-command N=JSON] [--names a,b,c] [--master-name x]"
---

# Quick Swarm Init

A quick swarm is one herdr tab: the master in pane 1, engineers in panes 2 to 5.
It runs only inside herdr; outside it the command refuses and says why.

1. Start it from this session's pane:

   `agentihooks quick up`

   `--agents` counts the master and engineers together: two engineers need
   `--agents 3`, three engineers need `--agents 4`. Four agents by default.
   `--agents 5` for four engineers, `--agents 2` for one. One
   harness for every engineer with `--harness codex`, or one per engineer in
   pane order with `--harness claude,codex,claude`.

   You decide what your crew is called. `--names` gives each engineer its
   session name in pane order, one per engineer, and `--master-name` names
   your own seat. Example: `agentihooks quick up --agents 4 --names marketer,video-director,publisher --master-name orchestrator`.
   Every handoff, relaunch, forced relaunch and retry gives the agent the same
   name again, so the operator finds it by that name in the console. Your own
   herdr pane takes the name at once and your successor starts under it. Seat
   ids stay `master`, `eng-1` and so on: `quick send` and the seat folders use
   those. Without the options an agent is called after the quick id and its
   seat, such as `quick-1a2b3c4d-eng-1`. A name holds lowercase letters, digits
   and dashes, starts with a letter and has at most 32 characters. A name given
   twice, one a live session or another crew has, and one of a swarm agent are
   refused before any pane opens.

   A crew that already runs gets a name one seat at a time:
   `agentihooks quick relaunch <seat> --name <name>`, your own seat `master`
   too. It ends the seat's session and starts it again in the same pane under
   the new name, from the handoff in its seat folder, so have the seat write its
   handoff first: what stands only in its conversation is lost.

   Authentication defaults to `--auth routed`. Use `--auth default` when the
   operator requests each native CLI's local login outside automatic quota
   tiers. Use `--auth named:reference` for an existing account suffix or token
   environment variable name. One choice applies to every engineer; a comma
   separated list gives one choice per engineer in pane order. For mixed
   Claude and Codex engineers, use references belonging to each harness.
   Pass references only. A missing reference is a refusal, with no routed
   fallback. Keep the current master login and global credentials unchanged.

   For saved local commands, pass literal JSON argv with `--command`, or
   repeat `--engineer-command` with `N=JSON` for engineer N, excluding the
   master. Example: `agentihooks quick up --agents 3 --harness claude,program --auth default --command '["/opt/local/claude-wrapper"]' --engineer-command '2=["/usr/bin/tail","-f","/opt/local/events.log"]'`.
   The command validates every executable before creating panes. Shell
   characters remain literal; credentials stay in the program's environment.
   Claude and Codex wrappers receive generated native arguments after their
   saved argv prefix, plus `AGENTIHOOKS_QUICK_PROMPT_FILE`. They must forward
   those arguments and the native profile and authentication environment.
   A `program` seat requires a command, uses process identity, and receives
   no agent prompt typing or automatic conversational handoff. Room messages
   remain stored. Relaunch and retry reuse the saved recipe. A program runs
   with the launcher environment only, never keys from the agentihooks env
   files, and always saves `default` authentication whatever `--auth` says. It
   runs in its own process group: anything it leaves in that group ends when
   it exits, and a forced relaunch kills a program that ignores the stop signal,
   with everything still in its group, before its successor starts.

   Done when the command
   prints the quick id, the folder and one line per seat.

2. Read the seats:

   `agentihooks quick status`

   Each line names the seat, its pane, its harness, its session name and its
   saved `auth` and `account`, safe command identity and lifecycle capabilities. Default and named modes stay outside automatic
   tiers through handoff, forced relaunch and retries. Done when every
   engineer's saved selection matches the request.

3. Set the Session Root Cron, the first thing you do as master:

   `agentihooks quick root-cron`

   It prints the exact call. Make it: CronCreate with that expression,
   recurring true and that prompt word for word, then see it in CronList. With
   a harness that has no session cron run `agentihooks quick root-cron --durable`
   instead. Every 30 minutes it reminds you to check for crew members idle or
   unresponsive and for monitors stale or stuck, and that a crew member not
   responsive for longer than one hour is replaced in place on its pane with
   its handoff. Add what this quick swarm must be reminded of with
   `agentihooks quick root-cron add "<reminder>"`. Done when CronList shows it.

4. You are now the master. Load the `quick-swarm-master` skill for how the
   swarm is built, how a seat launches and registers, how messages travel and
   how to troubleshoot or force a handoff. Follow the quick swarm block
   injected into this session: tell each engineer to wait for the operator,
   track each seat folder, and reach seats with SendMessage (Claude to
   Claude) or `agentihooks quick send <seat> "<text>"`. Read what seats sent
   you with `agentihooks quick room`.

## Hard rule: never trust a pane message as delivered

The operator, 24 November: "never fucking never trust in a pane message being
delivered you need to double check FUCKING ALWAYS THIS IS A MASTER RULE."

After typing a message into a seat's pane (herdr tab then Enter), read that
pane back and confirm the seat started working on it or queued it. If the text
still sits unsent in the input box, press Enter again and recheck. If it still
cannot be confirmed, report NOT SENT and send the message through the room
instead with `agentihooks quick send <seat> "<text>"`.

5. When the operator ends the quick swarm:

   `agentihooks quick stop`

   It removes the room and the registry. Seat folders stay for review.

If `quick up` refuses because herdr is missing, not running or this session is
outside a herdr pane, report the refusal word for word and stop.
