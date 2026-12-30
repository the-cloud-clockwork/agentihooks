The optional masters container reserves an idle base of 278 MiB per container,
plus 850 MiB for each master or slave admitted to its share of the hive. Worker
container figures are unchanged. Each pod pays its own idle base; the agent
budget is divided between the two pods, rounding up.

The isolated kind proof on 28 December 2026 measured the ready masters container
with no agents, using twelve cgroup `memory.current` readings five seconds apart.
The maximum rounded up to 278 MiB. Evidence: green Worker hive pod run
https://github.com/the-cloud-clockwork/agentihooks/actions/runs/52223092308,
implementation commit 97e74aa4067f. Both the single pod and ordered pair checks
passed. The proof records all samples and uses its newly measured base for the
pair, rather than treating this figure as a future measurement.
