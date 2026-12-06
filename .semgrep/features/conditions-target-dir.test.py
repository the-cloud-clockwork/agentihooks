# ok: feature-conditions-target-dir
def create_condition(*, step, matcher, name, script, session_id, scope="global", profile="", cwd=None):
    filename = f"{step}-{matcher}-{name}.sh"
    layer, directory = target_dir(scope, profile, cwd)
    if layer == "runtime" and hive_configured():
        raise ConditionError(HIVE_REFUSAL)
    path = directory / filename
    tmp = path.with_name(f".{filename}.tmp")
    tmp.write_text(script)
    os.replace(tmp, path)
    return {"path": str(path), "layer": layer}


# ruleid: feature-conditions-target-dir
def create_condition(*, step, matcher, name, script, session_id, scope="global", profile="", cwd=None):
    filename = f"{step}-{matcher}-{name}.sh"
    layer, directory = target_dir(scope, profile, cwd)
    path = directory / filename
    tmp = path.with_name(f".{filename}.tmp")
    tmp.write_text(script)
    os.replace(tmp, path)
    return {"path": str(path), "layer": layer}


# ruleid: feature-conditions-target-dir
def create_condition(*, step, matcher, name, script, session_id, scope="global", profile="", cwd=None):
    filename = f"{step}-{matcher}-{name}.sh"
    layer, directory = target_dir(scope, profile, cwd)
    if layer == "runtime" and hive_configured():
        raise ConditionError(HIVE_REFUSAL)
    path = runtime_dir() / filename
    tmp = path.with_name(f".{filename}.tmp")
    tmp.write_text(script)
    os.replace(tmp, path)
    return {"path": str(path), "layer": layer}


def import_condition(source, filename):
    tmp = runtime_dir() / f".{filename}.tmp"
    tmp.write_text(source.read_text())
    # ruleid: feature-conditions-target-dir
    os.replace(tmp, runtime_dir() / filename)


def _rebuild(cache, record):
    tmp = cache.with_name(f".{cache.name}.tmp")
    tmp.write_text(record)
    # ok: feature-conditions-target-dir
    os.replace(tmp, cache)
