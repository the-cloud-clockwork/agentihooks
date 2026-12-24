import pytest


@pytest.mark.feature("heartbeat-model-from-main-chain")
def test_a_sub_agent_call_beats_but_leaves_the_seat_model_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import hook_manager
    from hooks.context import swarm_heartbeat
    from scripts.swarm import safety_nudge

    beats: list[str] = []
    models: list[str] = []

    def beat(state: str, session: str = "") -> None:
        beats.append(state)

    def record(environ: object) -> None:
        return None

    def report(model: str) -> bool:
        models.append(model)
        return True

    monkeypatch.setattr(safety_nudge, "record", record)
    monkeypatch.setattr(swarm_heartbeat, "beat", beat)
    monkeypatch.setattr(swarm_heartbeat, "report", report)

    hook_manager._swarm_heartbeat("working", payload={"model": "claude-opus-5-5", "agent_id": "a361dd999f204a021"})
    assert beats == ["working"]
    assert models == []

    hook_manager._swarm_heartbeat("idle", payload={"model": "claude-fable-5-2"})
    assert beats == ["working", "idle"]
    assert models == ["claude-fable-5-2"]
