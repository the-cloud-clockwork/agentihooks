def retire(store, slug, master, now_ms):
    # ruleid: feature-one-reader-of-his-words
    answered = idle.last_answer(store.redis, slug, master.name)
    # ruleid: feature-one-reader-of-his-words
    if answered and now_ms - answered > operator_grace.GRACE_MS:
        return "ended"
    # ruleid: feature-one-reader-of-his-words
    return "ended" if typed_time.last(slug, master.name) is None else ""


def hears(prompt, slug):
    # ruleid: feature-one-reader-of-his-words
    if re.search(r"\bkeep\s+going\b", prompt):
        return "keep"
    # ruleid: feature-one-reader-of-his-words
    if "handoff now" in prompt.lower():
        return "handoff"
    # ruleid: feature-one-reader-of-his-words
    return keep_going.order(prompt) if is_operator_prompt(prompt, slug) else ""


def parses(text):
    # ruleid: feature-one-reader-of-his-words
    going = re.compile(r"\bkeep\s+going\b")
    # ruleid: feature-one-reader-of-his-words
    return idle.said(text) if going.search(text) else None


def looks(redis, slug, master):
    # ruleid: feature-one-reader-of-his-words
    if unsent.stands(master.pane_id, {}, slug):
        return "writes"
    # ruleid: feature-one-reader-of-his-words
    if idle.last_unsent(redis, slug, master.name):
        return "wrote"
    # ruleid: feature-one-reader-of-his-words
    return "phones" if typed_time.last_phone(slug, master.name) else ""


def asks(store, slug, master, live, now_ms):
    # ok: feature-one-reader-of-his-words
    if operator_grace.keeps(store, slug, master, live, now_ms):
        return "stays"
    # ok: feature-one-reader-of-his-words
    operator_grace.refuse(store, slug, [master], {master.name}, now_ms)
    # ok: feature-one-reader-of-his-words
    if "handoff" in master.state or re.search(r"keep the pane", master.note):
        return ""
    # ok: feature-one-reader-of-his-words
    return "" if keep_going.held(master.conversation_id) else "limit"
