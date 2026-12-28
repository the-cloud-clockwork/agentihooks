The optional masters container reserves an idle base of 244 MiB per container,
plus 850 MiB for each master or slave admitted to its share of the hive. Worker
container figures are unchanged. Each pod pays its own idle base; the agent
budget is divided between the two pods, rounding up.

The isolated kind proof on 28 December 2026 measured the ready masters container
with no agents, using twelve cgroup `memory.current` readings five seconds apart.
The maximum rounded up to 244 MiB. Evidence: Worker hive pod run
https://github.com/the-cloud-clockwork/agentihooks/actions/runs/52220365999,
implementation commit 99cf1624fb20dfe8e3afe4c49e74c9596e34f90b. Its single pod
checks passed; its subsequent pair migration found an immutable storage Job in
the proof harness. The proof records all samples and uses its newly measured
base for the pair, rather than treating this figure as a future measurement.
