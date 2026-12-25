# Post merge proof

A master or planner declares required post merge evidence on a code or CI task:

```bash
agentihooks api --slug example --as master task set task-name contract.after=yes
```

Set `contract.must`, `contract.check` and `contract.judge` to name the target,
measurement and reviewer. Completion requires nonempty `proof.command` and
`proof.output`, recorded through `swarm done --command ... --output ...` or task
proof fields. The judge checks that the recorded output meets the named target.

When the registered pull request merges with proof still missing, the task
reopens as `state=open, awaiting=verify`. Its pull request and handoff survive;
the released worktree is removed. A live engineer retains ownership until it
leaves. The task and its issue remain open until the evidence is recorded and
the task closes. Ordinary code tasks still close on merge.

A task awaiting its proof is claimable like any other; the engineer who takes it records the proof. While the owner
of the merged pull request still holds the task, `contract.after_at`, a string containing Unix milliseconds, sets how
long its declared proof wait lasts. The master clears `awaiting` with `task set task-name awaiting=`.
