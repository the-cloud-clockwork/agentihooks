# Lint rule transitions

The lab grades a development candidate with the last promoted development
revision. That revision supplies the workflow, checker implementation,
imports, tool configuration and versions. Candidate source and its recorded
baselines or allowlists are measured data. Letting a candidate replace its
own checker could hide a violation by returning success or relaxing a limit.
A matching allowlist cannot prove that arbitrary checker code stays strict.

The landing command checks compatibility when the landing changes a lint
rule. It compares with the current development branch, so an earlier rule
change does not make an unrelated landing ask for a grade. Ordinary source,
data alone and changes to other workflow jobs remain outside this check.

Only the lab's completed lint verdict for the exact repository, rebased
candidate, promoted base and grader can permit that transition. An expired,
superseded or different test merge verdict cannot pass it. Another failed lab
check does not hold this landing. The grade request uses the existing lab
remote with an explicit promoted base and no relay branch. It requests a
normal grade and consumes lint independently.

A red lint verdict refuses the transition and names its recovery:

1. Land the rule with source and data accepted by both checker versions.
2. Wait until that compatible rule is released.
3. Land the source and data that require the newly promoted checker.

For the module hook correction, the first landing teaches the checker about
module hooks while keeping the old data and source compatible. After its
release, adding the hook and reducing its recorded count passes under that
promoted checker. A checker weakened to overlook additional unused names
cannot change what the protected checker measures.

Missing evidence remains pending: the command requests the exact grade and
names its link. Wait for that lab check, then run the landing command again.
A rebase or a newer promoted base requires matching evidence again. The lab
keeps its existing checks and remains the authority.
