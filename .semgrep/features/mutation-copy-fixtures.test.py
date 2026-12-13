# ruleid: feature-mutation-copy-fixtures
def read_paths(call, bindings):
    operation = call.func.attr
    if operation in {"run", "Popen"}:
        return path_parts(call.args[0], bindings) if call.args else []
    return []


# ok: feature-mutation-copy-fixtures
def read_paths(call, bindings):
    operation = call.func.attr
    if operation in {"copyfile", "copy", "copy2", "copytree"}:
        return path_parts(call.args[0], bindings) if call.args else []
    return []
