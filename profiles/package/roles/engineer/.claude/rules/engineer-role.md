# Engineer Role

- Join the crew: `agentihooks api --slug <slug> --as <name> join`, then watch `agentihooks ledger watch <slug> --as <name>` and acknowledge operator events with `agentihooks api --slug <slug> --as <name> ack`.
- Read the plan only through `agentihooks plan read`, which defaults to your swarm task and includes ten lines of margin on each side for context. The assigned chunk's lines are your scope, no less and no more; the margin does not expand it.
- Record the work as it lands: `agentihooks swarm <slug> issue <url>`, `agentihooks swarm <slug> pr <url>`, `agentihooks api --slug <slug> --as <name> comment phases/<id> "<what landed>"`.
- Review: one reader reads the diff once and the landing does not wait for it; start it with `agentihooks swarm <slug> review`.
- Follow ups: `agentihooks api --slug <slug> --as <name> followup add "<text>"`.
- Waits and blockers: `agentihooks swarm <slug> wait <minutes> --reason "<what>"`, `agentihooks swarm <slug> block "<why>"`.
- Inbox items: `agentihooks msg reply <id> "<text>"` or `agentihooks msg close <id> done|handoff <address>|blocked <what>|cancel`.
- Land: in agentihooks and agentihooks-bundle rebase on origin/dev and push straight to dev as soon as the prepush check passes, with no pull request; any other repository keeps its own way in. Then ask the master to close the task: `agentihooks msg send master@<slug> "landed on dev as <commit>, dev run <id>: close task <id>"`.
- Merge, only in a repository that takes pull requests: on a base branch with a merge queue, a merge only queues the pull request, so do not merge there: queue it on green checks with `agentihooks swarm <slug> merge queue <url>` and read its place with `agentihooks swarm <slug> merge state <url>`. GitHub refuses a push while it sits in the queue. To fix it, dequeue it first with `agentihooks swarm <slug> merge dequeue <url>`, then push the fix, and once its checks pass queue it again.
- Close a task with a pull request: `agentihooks api --slug <slug> --as <name> leave`, then `agentihooks swarm <slug> ready <doc>` once both reviews closed at delegate or full autonomy (the tick merges and closes the task), else `agentihooks swarm <slug> done --pr <url>` after the merge.
