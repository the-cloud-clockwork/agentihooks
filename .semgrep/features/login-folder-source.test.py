import shutil


def copied_from_the_caller(folder, environ):
    # ruleid: feature-login-folder-source
    return _rebuild(folder, claude_home(environ), config=None)


def copied_through_a_name(folder, environ):
    rendered = claude_home(environ)
    # ruleid: feature-login-folder-source
    return login._rebuild(folder, rendered)


def copied_from_the_variable(folder, environ):
    # ruleid: feature-login-folder-source
    shutil.copytree(environ["CLAUDE_CONFIG_DIR"], folder)
    # ruleid: feature-login-folder-source
    shutil.copytree(Path(environ.get("CLAUDE_CONFIG_DIR") or "x"), folder)


def linked_to_the_caller(folder, environ):
    # ruleid: feature-login-folder-source
    (folder / "CLAUDE.md").symlink_to(claude_home(environ) / "CLAUDE.md")


def config_of_the_caller(folder, source, environ):
    # ruleid: feature-login-folder-source
    return _rebuild(folder, source, config=claude_json(environ))


def linked_slot_of_the_caller(folder, environ):
    # ruleid: feature-login-folder-source
    return slot_links.build(folder, claude_home(environ), {})


def resolved_and_then_ignored(folder, environ):
    source = outside_login(environ)
    # ruleid: feature-login-folder-source
    return _rebuild(folder, claude_home(environ), config=source)


def from_the_resolver(folder, environ):
    source = outside_login(environ)
    rendered = claude_home(source)
    # ok: feature-login-folder-source
    (folder / "CLAUDE.md").symlink_to(rendered / "CLAUDE.md")
    # ok: feature-login-folder-source
    return _rebuild(folder, rendered, config=claude_json(source))


def from_the_resolver_at_once(folder, environ):
    # ok: feature-login-folder-source
    return slot_links.build(folder, claude_home(outside_login(environ)), {})
