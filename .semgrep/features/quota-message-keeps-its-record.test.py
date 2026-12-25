def directive(decision, session_id, cwd):
    quota_refresh.told(session_id, {"seven_day": (decision.week_used, decision.week_limit)}, time.time())
    # ok: feature-quota-message-keeps-its-record
    return render(decision, session_id, cwd)


def pretool(session_id, cwd):
    decision = evaluate(session_id)
    # ruleid: feature-quota-message-keeps-its-record
    return None, render(decision, session_id, cwd)


def early_warning(session_id):
    # ruleid: feature-quota-message-keeps-its-record
    return _warning_text("alpha", "7-day", 91, None, 98)


def guard_model_limit(payload, reason):
    quota_refresh.told(payload["session_id"], {"fable": (100, 100)}, time.time())
    # ok: feature-quota-message-keeps-its-record
    raise BlockAction(reason)


def guard_without_a_record(reason):
    # ruleid: feature-quota-message-keeps-its-record
    raise BlockAction(reason)


def notices(inbox, agent, text, windows):
    # ok: feature-quota-message-keeps-its-record
    inbox.send("swarm", agent.name, text, ref=quota_refresh.order_ref(windows))
    # ruleid: feature-quota-message-keeps-its-record
    inbox.send("swarm", agent.name, text)
    # ruleid: feature-quota-message-keeps-its-record
    inbox.send("swarm", agent.name, text, ref="quota")


def notice_with_a_reference_out_of_sight(inbox, agent, text, ref):
    # ruleid: feature-quota-message-keeps-its-record
    inbox.send("swarm", agent.name, text, ref=ref)
