# ok: feature-conditions-target-dir
def create_condition(*, name, script, scope="global", profile="", cwd=None):
    filename = f"pre-bash-{name}.sh"
    layer, directory = target_dir(scope, profile, cwd)
    if hive_configured() and _layer_reason(layer, directory):
        raise ConditionError(HIVE_REFUSAL)
    path = directory / filename
    tmp = path.with_name(f".{filename}.tmp")
    tmp.write_text(script)
    os.replace(tmp, path)
    return {"path": str(path), "layer": layer}


# ruleid: feature-conditions-target-dir
def create_condition(*, name, script, scope="global", profile="", cwd=None):
    filename = f"pre-bash-{name}.sh"
    layer, directory = target_dir(scope, profile, cwd)
    path = directory / filename
    tmp = path.with_name(f".{filename}.tmp")
    tmp.write_text(script)
    os.replace(tmp, path)
    return {"path": str(path), "layer": layer}


# ruleid: feature-conditions-target-dir
def create_condition(*, name, script, scope="global", profile="", cwd=None):
    filename = f"pre-bash-{name}.sh"
    layer, directory = target_dir(scope, profile, cwd)
    if hive_configured() and _layer_reason(layer, directory):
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


def _record_ttl(directory, records):
    tmp = directory / f"{TTL_FILE}.tmp"
    tmp.write_text(json.dumps(records))
    # ruleid: feature-conditions-target-dir
    os.replace(tmp, directory / TTL_FILE)


def _write_json(path: Path, record: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(record))
    # ok: feature-conditions-target-dir
    os.replace(tmp, path)


def _write_json(path: Path, script: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(script)
    # ruleid: feature-conditions-target-dir
    os.replace(tmp, path)


def _write_text(path: Path, record: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(record))
    # ruleid: feature-conditions-target-dir
    os.replace(tmp, path)


def record_ends(directory, cache, records):
    # ok: feature-conditions-target-dir
    _write_json(directory / TTL_FILE, records)
    # ok: feature-conditions-target-dir
    _write_json(cache, records)


def stage_condition(directory, name, record):
    # ruleid: feature-conditions-target-dir
    _write_json(directory / name, record)
    path = directory / name
    # ruleid: feature-conditions-target-dir
    _write_json(path, record)
