import pytest

from hooks.context import checkpoint_trigger


@pytest.fixture(autouse=True)
def unmastered(monkeypatch):
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_SWARM_TASK", raising=False)


@pytest.fixture
def master(monkeypatch):
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "demo")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "master")


@pytest.mark.feature("checkpoint-word-triggers-the-swarm-checkpoint-skill")
@pytest.mark.parametrize("prompt", ["checkpoint", "Checkpoint", "  CHECKPOINT  ", "checkpoint\n"])
def test_the_sole_typed_word_checkpoint_in_a_master_pane_injects_the_directive(master, prompt):
    assert checkpoint_trigger.observe("s1", prompt, True) == checkpoint_trigger.NOTICE


@pytest.mark.feature("checkpoint-word-triggers-the-swarm-checkpoint-skill")
@pytest.mark.parametrize("prompt", ["what changed since last checkpoint?", "checkpoint it", "give me a checkpoint"])
def test_the_word_checkpoint_inside_a_longer_prompt_injects_nothing(master, prompt):
    assert checkpoint_trigger.observe("s1", prompt, True) == ""


@pytest.mark.feature("checkpoint-word-triggers-the-swarm-checkpoint-skill")
def test_an_untyped_relayed_checkpoint_prompt_injects_nothing(master):
    assert checkpoint_trigger.observe("s1", "checkpoint", False) == ""


@pytest.mark.feature("checkpoint-word-triggers-the-swarm-checkpoint-skill")
def test_a_non_master_session_typing_checkpoint_injects_nothing():
    assert checkpoint_trigger.observe("s1", "checkpoint", True) == ""


def test_the_hook_injects_the_notice_uncompressed_and_unlogged(monkeypatch, master):
    from hooks import hook_manager

    injected = []
    monkeypatch.setattr("hooks.common.inject_context", lambda *a, **k: injected.append((a, k)))
    hook_manager._checkpoint_trigger({"session_id": "s1", "prompt": "checkpoint"}, True)
    assert injected == [((checkpoint_trigger.NOTICE,), {"also_log": False, "skip_compression": True, "kind": "alert"})]


def test_a_failing_trigger_check_is_logged_and_never_raises_into_the_hook(monkeypatch):
    from hooks import hook_manager

    logged = []
    monkeypatch.setattr(checkpoint_trigger, "observe", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    monkeypatch.setattr(hook_manager, "log", lambda *a: logged.append(a))
    hook_manager._checkpoint_trigger({"session_id": "s1", "prompt": "checkpoint"}, True)
    assert logged == [("checkpoint trigger failed", {"error": "disk full"})]
