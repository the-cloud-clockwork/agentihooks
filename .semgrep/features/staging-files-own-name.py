import os
import secrets
import threading
import uuid
from pathlib import Path

from scripts.aicode_tokens import atomic_write


def shared_name(path: Path, text: str) -> None:
    # ruleid: feature-staging-files-own-name
    staged = path.with_name(f".{path.name}.{os.getpid()}")
    staged.write_text(text)
    os.replace(staged, path)


def shared_suffix(path: Path, text: str) -> None:
    # ruleid: feature-staging-files-own-name
    staged = path.with_suffix(f".{os.getpid()}.tmp")
    staged.write_text(text)
    staged.replace(path)


def shared_plain_text(path: Path, text: str) -> None:
    # ruleid: feature-staging-files-own-name
    staged = path.with_name(path.name + "." + str(os.getpid()))
    staged.write_text(text)
    staged.replace(path)


def shared_in_a_folder(folder: Path, path: Path, text: str) -> None:
    # ruleid: feature-staging-files-own-name
    staged = folder / f"{path.name}.{os.getpid()}"
    staged.write_text(text)
    os.replace(staged, path)


def shared_in_a_folder_moved_by_itself(folder: Path, path: Path, text: str) -> None:
    # ruleid: feature-staging-files-own-name
    staged = folder / f"{path.name}.{os.getpid()}"
    staged.write_text(text)
    staged.replace(path)


def shared_text_name(path: Path, text: str) -> None:
    # ruleid: feature-staging-files-own-name
    staged = f"{path}.{os.getpid()}"
    Path(staged).write_text(text)
    os.replace(staged, path)


def shared_joined_name(folder: str, path: Path, text: str) -> None:
    # ruleid: feature-staging-files-own-name
    staged = os.path.join(folder, f"{path.name}.{os.getpid()}")
    Path(staged).write_text(text)
    os.replace(staged, path)


def shared_named_in_the_move(folder: Path, path: Path) -> None:
    # ruleid: feature-staging-files-own-name
    os.replace(folder / f"{path.name}.{os.getpid()}", path)


def through_the_shared_write(path: Path, text: str) -> None:
    # ok: feature-staging-files-own-name
    atomic_write(path, text.encode(), 0o600)


def own_random_name(path: Path, target: str) -> None:
    # ok: feature-staging-files-own-name
    staged = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    staged.symlink_to(target)
    staged.replace(path)


def own_name_beside_the_process_number(path: Path, text: str) -> None:
    # ok: feature-staging-files-own-name
    staged = path.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex}.tmp")
    staged.write_text(text)
    os.replace(staged, path)


def own_name_before_the_process_number(path: Path, text: str) -> None:
    # ok: feature-staging-files-own-name
    staged = path.with_name(f"{uuid.uuid4().hex}.{os.getpid()}")
    staged.write_text(text)
    os.replace(staged, path)


def own_name_per_thread(path: Path, text: str) -> None:
    # ok: feature-staging-files-own-name
    staged = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}")
    staged.write_text(text)
    staged.replace(path)


def record_of_a_process(folder: Path, text: str) -> None:
    # ok: feature-staging-files-own-name
    record = folder / f"stacks-{os.getpid()}.txt"
    record.write_text(text)
