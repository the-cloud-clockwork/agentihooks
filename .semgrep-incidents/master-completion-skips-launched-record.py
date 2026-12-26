from typing import Any


def launched_record_passed_over(agent: Any) -> bool:
    # ruleid: master-completion-skips-launched-record
    return agent.state in ("starting", "working") and not (agent.execution_id or agent.launched_at)


def launch_time_read_first(agent: Any) -> bool:
    # ruleid: master-completion-skips-launched-record
    return agent.state in ("starting", "working") and not (agent.launched_at or agent.execution_id)


def record_with_no_execution_taken(agent: Any) -> bool:
    # ok: master-completion-skips-launched-record
    return agent.state in ("starting", "working") and not agent.execution_id
