# Experts

Start an expert for one hard task or problem with a saved mission. Its effort
ceiling defaults to high through `AGENTIHOOKS_EXPERT_EFFORT_MAX`; its swarm
lineage cap defaults to two through `AGENTIHOOKS_EXPERT_AGENT_CAP`. Read
`agentihooks swarm <slug> expert status` for values, sources and places taken.
It ends on accepted mission proof or its inability report to the front door,
and takes no next mission. The expert raised after one hour blocked follows
the same policy.
