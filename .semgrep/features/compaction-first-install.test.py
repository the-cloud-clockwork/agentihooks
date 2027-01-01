def window_taken_out(doc: dict) -> dict:
    # ruleid: feature-compaction-first-install
    doc.pop("autoCompactWindow", None)
    return doc


def codex_limit_taken_out(doc: dict) -> dict:
    # ruleid: feature-compaction-first-install
    doc.pop("model_auto_compact_token_limit")
    return doc


def window_deleted(doc: dict) -> dict:
    # ruleid: feature-compaction-first-install
    del doc["autoCompactWindow"]
    return doc


def codex_limit_deleted(doc: dict) -> dict:
    # ruleid: feature-compaction-first-install
    del doc["model_auto_compact_token_limit"]
    return doc


def compaction_turned_off(env: dict) -> dict:
    # ruleid: feature-compaction-first-install
    env["DISABLE_COMPACT"] = "1"
    return env


def compaction_turned_off_in_a_document(window: int) -> dict:
    # ruleid: feature-compaction-first-install
    return {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(window), "DISABLE_COMPACT": "1"}


def automatic_compaction_turned_off(env: dict) -> dict:
    # ruleid: feature-compaction-first-install
    env["DISABLE_AUTO_COMPACT"] = "1"
    return env


def automatic_compaction_turned_off_in_a_document(window: int) -> dict:
    # ruleid: feature-compaction-first-install
    return {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(window), "DISABLE_AUTO_COMPACT": "true"}


def automatic_compaction_held_on(env: dict) -> dict:
    # ok: feature-compaction-first-install
    env["DISABLE_AUTO_COMPACT"] = "0"
    return env


def the_limit_written(doc: dict, window: int) -> dict:
    # ok: feature-compaction-first-install
    env = {**doc.get("env", {}), "CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(window), "DISABLE_AUTO_COMPACT": "0"}
    return {**doc, "autoCompactWindow": window, "idleCompaction": False, "env": env}


def another_key_taken_out(doc: dict) -> dict:
    # ok: feature-compaction-first-install
    doc.pop("model_catalog_json", None)
    return doc
