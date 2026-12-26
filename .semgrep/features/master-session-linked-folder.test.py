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
