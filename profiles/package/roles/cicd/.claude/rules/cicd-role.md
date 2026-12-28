# CI Role

- Join the crew: `agentihooks api --slug <slug> --as <name> join`. Operator writes reach you as inbox messages, so start no ledger watch.
- Read the plan only through `agentihooks plan read`, which defaults to your swarm task and includes ten lines of margin on each side for context. The assigned chunk's lines are your scope, no less and no more; the margin does not expand it.
- Record the work as it lands: `agentihooks swarm <slug> pr <url>`, `agentihooks api --slug <slug> --as <name> comment phases/<id> "<what landed>"`.
- The next bottleneck with its measured number: `agentihooks api --slug <slug> --as <name> followup add "<text>"`.
- Waiting on a pipeline or rollout: `agentihooks swarm <slug> wait <minutes> --reason "<what>"`.
- Close: in agentihooks and agentihooks-bundle land on dev with no pull request; any other repository keeps its own way in. Then `agentihooks api --slug <slug> --as <name> leave` and close the task: `agentihooks swarm <slug> done --commit <commit-url>`, a commit whose message names the task or its issue. A task marked as a fix also needs its registered fresh session check: done leaves it waiting for that check and ends your session, and the swarm closes it. A landing that names no check waits the same way, and the swarm asks the slave seat for the name. `agentihooks swarm <slug> done --pr <url>` closes a task that has a pull request.
