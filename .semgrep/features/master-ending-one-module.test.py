import dataclasses
from dataclasses import replace

FINISHED = "finished"


def planted(store, slug, master):
    # ruleid: feature-master-ending-one-module
    store.put_agent(slug, replace(master, state="finished"))


def planted_with_more(store, slug, master, now_ms):
    # ruleid: feature-master-ending-one-module
    done = dataclasses.replace(master, idle_ticks=0, state="finished", started_at=now_ms)
    store.put_agent(slug, done)


def planted_by_name(store, slug, master):
    # ruleid: feature-master-ending-one-module
    store.put_agent(slug, replace(master, state=FINISHED))


def planted_by_foreign_name(store, slug, master, states):
    # ruleid: feature-master-ending-one-module
    store.put_agent(slug, replace(master, state=states.FINISHED))


def planted_under_a_guard_for_masters(store, slug, agent):
    if agent.lane == MASTER:
        # ruleid: feature-master-ending-one-module
        store.put_agent(slug, replace(agent, state="finished"))


def planted_before_another_is_dropped(store, slug, master, other):
    # ruleid: feature-master-ending-one-module
    store.put_agent(slug, replace(master, state="finished"))
    store.drop_agent(slug, other.name)


def through_the_module(store, slug, master):
    # ok: feature-master-ending-one-module
    operator_grace.end(store, slug, master)


def engineer_or_ci(store, slug, agent):
    if agent.lane != MASTER:
        store.release(slug, agent.task, agent.name)
        # ok: feature-master-ending-one-module
        store.put_agent(slug, replace(agent, state="finished"))


def _retire(store, slug, agent, exit_text):
    store.release(slug, agent.task, agent.name)
    # ruleid: feature-master-ending-one-module
    store.put_agent(slug, replace(agent, state="finished"))


def _end(slug, store, seat, why=CLOSED):
    # ok: feature-master-ending-one-module
    store.put_agent(slug, replace(seat, state="finished"))
    return f"ended dispatcher {seat.name}: {why}"


def _end(slug: str, store: Any, agent: AgentRecord) -> list[str]:
    store.clear_handoff(slug, agent.task)
    # ok: feature-master-ending-one-module
    store.put_agent(slug, replace(agent, state="finished"))
    return [agent.name]


def close(store: Any, slug: str, ended: expert_lineage.Lineage, text: str) -> None:
    for agent in store.agents(slug):
        if agent.name == ended.ended_by and agent.state != "finished":
            # ok: feature-master-ending-one-module
            store.put_agent(slug, replace(agent, state="finished"))


def _end_of_a_master(store, slug, master):
    # ruleid: feature-master-ending-one-module
    store.put_agent(slug, replace(master, state="finished"))


def failed_launch(store, spec, agent, now_ms):
    try:
        # ok: feature-master-ending-one-module
        store.put_agent(spec.slug, replace(agent, state="finished"))
        store.drop_agent(spec.slug, agent.name, now_ms)
    finally:
        pass


class Store:
    def project_legacy(self, slug: str, agent: AgentRecord, managed) -> bool:
        def write(pipe) -> bool:
            # ok: feature-master-ending-one-module
            written = replace(agent, state="finished") if _finished_life(agent) else agent
            return bool(written)

        return write(None)


def _resolve(current: AgentRecord, agent: AgentRecord, *, revive: bool = False) -> tuple[AgentRecord, bool]:
    written = agent
    if current.state == "finished":
        # ok: feature-master-ending-one-module
        written = replace(written, state="finished")
    return written, revive


def other_state(store, slug, master):
    # ok: feature-master-ending-one-module
    store.put_agent(slug, replace(master, state="working"))
