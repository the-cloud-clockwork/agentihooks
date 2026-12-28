---
title: Build scope at landing
parent: Reference
---

# Build scope at landing

`agentihooks swarm SLUG land` compares the files changed by the committed branch
with the kept areas of its traced plan and task territory before each push.
This includes changes made through shell commands. It compares against fetched
`origin/dev`, so changes already on dev are excluded. Both sides of a rename
and deleted files count as changes.

The separate `build-landing` gate starts in `observe` mode. Existing enforced
`build` settings do not enable this new hold. Outside files are named in the
swarm gate log, and the landing continues. Read those observations through
`agentihooks swarm SLUG status` and compare them with the actual plan and
landed changes before explicitly enabling enforcement for this gate. An
unreadable comparison is recorded as a fail-open finding.

A file named by the kept plan, task territory or the shared build exemptions
passes. An unchecked plan retains the existing counted passage.

For a repair ordered by a master or slave, record the scope ruling on the task,
append the repair piece to the plan and run `agentihooks swarm SLUG trace-plan`
again. The existing scope authorization lets the trace keep an ordered repair.
Alternatively, an authorized master or slave can run
`agentihooks swarm SLUG lift AGENT build-landing` for the established temporary
task lift. Lifted outside changes still produce an observation. Neither route
changes the scope of unrelated work.
