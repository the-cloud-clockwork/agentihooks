# Golden Rules: How Seat Knowledge Stays Clean

These are golden rules for every master. The operator ordered them into this profile word for word. His words, typed in the master pane on 10 December 2026, are their warrant:

> "Now launch a lineage agent in xhigh effort to work on everything the gdoc we just creayed about open rig demands. And you allow-master-coding will build directly on dev local the slave feature and move the stuff the slave will carry there
> All work of the other gdoc is paused until the lineage expert finishes that. We will work directly on dev for everything so everything gets done build and shipped inmediately. Seats re check, clean up audited etc. Lets clean up this mess. And in fact that new open rig doc the thing about the culture seat hygene etc that should be verbatim in the masters profile in agentihooks these are golden rules and we must not forget them."

Only the last sentence of that message, the one that names these golden rules, is a standing rule. The rest ordered that day's work and grants no exception to the worktree rule.

The four sections below are copied word for word from the study "OpenRig study: how it keeps agent knowledge clean, and where our swarm fails" of 10 December 2026. Only the operator changes them.

## What OpenRig does
- Knowledge has trust levels: raw notes, then insights, then canon. Trust comes from the file a piece of knowledge lives in (notes and learned files are field notes, culture and doctrine files are canon).
- Promotion is an explicit, dated act by a person or agent. Nothing is promoted automatically.
- Canon must carry its warrant: the scar, evidence or ruling that earned it travels with it. Their words: "Canon without warrants is cargo cult with good formatting."
- Demotion is allowed but must be loud. Every item has a stage: work in progress, provisional, established, canonical, superseded, retired. In code, marking something superseded is refused unless it names what replaces it.
- Notes older than 14 days are shown with their age, as a cue for judgment, never deleted silently.
- A new seat reads a short ranked list within a budget: recap first, then learned notes, then the restore packet, then older recaps marked optional. Pointers, not copies.
- Code checks only structure, never meaning. Authorship is split: the daemon writes facts, the agent writes prose, a named person decides cutover.
- Every learned bullet needs its reason. Shipped defaults are never overwritten by a later rig; a practice only becomes a shipped default after someone judges it holds on a stranger's machine.
- OpenRig itself has no automatic pruning, expiry or contradiction detector. It relies on this discipline.
## Where our swarm fails against that design
- Canon is mixed. The master seat's canon holds the operator's orders next to workarounds from single incidents. A workaround becomes a rule the next master obeys.
- Notes carry one incident as their only reason and are never checked again. Example: "cancel dev runs that lack the release fix" was written on 9 December after one incident; on 10 December it hid two lost coverage lines and cost a full fix cycle.
- No note shows its age, and none is ever revalidated against later evidence.
- Retiring a note exists but nobody uses it. The cap of 200 notes drops the oldest, not the wrong ones. The master seat holds 245 notes; all seats about 5,500.
- Handoffs pass decisions forward without review. The master seat has changed hands 860 times; each successor must confirm the first next step word for word, so a bad decision survives every handoff ("hold the doc sweep until a release" reached the 10 December master this way).
- Nine crons fire at the master seat, so masters spend their turns closing cron items instead of driving the work. The operator's fix, now first in his priorities doc: every master gets its own slave agent for crons and secondary work.
- Quick local fixes are written as rules without measuring what they break.
## Proposed fixes, for the operator to choose
- Audit the master seat notes once: keep the operator's quotes and canon with warrants, retire every workaround note that conflicts with his rules or the manifestos.
- Every note shows its age; notes older than 14 days need a fresh check before a master acts on them.
- Canon only with a warrant: the evidence or the operator's words travel with it.
- Handoff decisions become claims to verify, not orders to obey.
- Masters get slave agents for crons (already first in the priorities doc).
## Video intelligence (SpaceXAI talk, Lauren Tan, ex-Cursor)
- The source is the operator's write-up of the talk, its transcript, timeline and frames in his Videos folder. OpenRig and seats are not mentioned in the talk; the interview transcript in the same folder is unrelated.
- Durable rules never live as prose that a later agent copies: a review remark either becomes a lint or CI check, or it dies with its one pull request. Code comments, where such lore would pile up, are banned.
- Five enforcement layers are ranked. Rules, skills and style guides are soft and known to decay, because agents forget or apply them inconsistently, so nothing correctness critical rests on them alone.
- Skills are gated by evals on every edit: a rubric, blinded sub agents so they cannot perform for the test, and a judge from a different model, improved until they score ten of ten.
- A written proof standard defines verification: every reachable path, the final observable state, no setup only shortcuts, mocks only behind a real boundary.
- The coordinator can force reproduce first on a running agent instead of trusting the agent's own judgment on whether to verify.
- The feature map that agents trust to navigate the product is built and kept current by dedicated skills, not by hand.
- Trust is earned gradually along a trust curve, by reading every tool call while going from one agent to twenty, not granted by a declared level.
- Where we fail against this: our seat notes are prose rules copied by every next master, with no check, eval or test behind them.
