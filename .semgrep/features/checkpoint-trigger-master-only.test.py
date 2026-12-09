# ruleid: checkpoint-trigger-master-only
def observe(session_id, prompt, typed):
    if not (session_id and typed):
        return ""
    return NOTICE if TRIGGER.match(str(prompt)) else ""


# ok: checkpoint-trigger-master-only
def observe(session_id, prompt, typed):
    from hooks.context import master_coding

    if not (session_id and typed and master_coding.is_master(session_id)):
        return ""
    return NOTICE if TRIGGER.match(str(prompt)) else ""
