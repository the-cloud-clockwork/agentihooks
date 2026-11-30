from scripts.instruction_register.gateway import RequestError, Settings, _chat


def swallowed(config: Settings) -> tuple[int, ...]:
    # ruleid: instruction-judge-request-failure
    try:
        answer = _chat(config, config.judge_model, "judge", {})
        return tuple(answer["superseded"])
    except ValueError:
        return ()


def propagated(config: Settings) -> tuple[int, ...]:
    # ok: instruction-judge-request-failure
    try:
        answer = _chat(config, config.judge_model, "judge", {})
        return tuple(answer["superseded"])
    except RequestError:
        raise
    except ValueError:
        return ()
