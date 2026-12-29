### Added

- Every profile declares the class of its agent as `otel.agent_class` in `profile.yml`, an agent package in `command.yml`, and `agentihooks profile classes` lists them and fails on one that does not. `hooks.context.agent_class.of_agent` gives the class of a swarm agent from its lane and profile, `of_session` the class of a session. An agent without one is `unclassified` and starts as before. All shipped profiles declare theirs.
