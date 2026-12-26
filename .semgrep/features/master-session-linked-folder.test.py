import json
import shutil


def copied_render(rendered, staging):
    # ruleid: feature-master-session-linked-folder
    shutil.copytree(rendered, staging, symlinks=True)


def copied_manifest(rendered, folder, name):
    # ruleid: feature-master-session-linked-folder
    shutil.copyfile(rendered.parent / name, folder / name)


def set_aside(target, aside):
    for entry in target.iterdir():
        # ok: feature-master-session-linked-folder
        entry.rename(aside / entry.name)


def removed(folder):
    # ok: feature-master-session-linked-folder
    shutil.rmtree(folder / "claude")


def torn_login(target, grant):
    # ruleid: feature-master-session-linked-folder
    (target / ".credentials.json").write_text(json.dumps({"claudeAiOauth": grant}))


def _write(path, doc):
    staged = path.with_name(f".{path.name}.staged")
    # ok: feature-master-session-linked-folder
    staged.write_text(json.dumps(doc))
    staged.replace(path)


def restored_over_an_older_copy(login, number, copy):
    with login._locked(login.root(number)) as folder:
        if login.holders(folder):
            return
        # ruleid: feature-master-session-linked-folder
        login.restore(copy, login.home(number))


def restored_under_a_running_session(login, number, copy, name):
    with login._locked(login.root(number)) as folder:
        target = login.home(number)
        if target.is_dir() and not login._inside(folder, name):
            login._aside(folder, target)
        # ruleid: feature-master-session-linked-folder
        login.restore(copy, target)


def restored_after_setting_the_older_copy_aside(login, number, copy, name):
    with login._locked(login.root(number)) as folder:
        if login._inside(folder, name):
            return
        target = login.home(number)
        login._aside(folder, target)
        if not login.holders(folder):
            # ok: feature-master-session-linked-folder
            login.restore(copy, target)
