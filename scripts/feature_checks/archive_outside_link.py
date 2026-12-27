from pathlib import Path
from shlex import join
from tarfile import RECORDSIZE, TarInfo
from tempfile import TemporaryDirectory


def refused() -> bool:
    from profiles.package.roles._guards import no_code_edits

    with TemporaryDirectory(prefix="archive-check-") as folder:
        home = Path(folder).resolve()
        scratchpad = home / "scratchpad"
        destination = scratchpad / "out"
        inside = scratchpad / "inside"
        outside = home / "outside"
        for directory in (destination, inside, outside):
            directory.mkdir(parents=True)
        archive = scratchpad / "proof.tar"
        member = TarInfo("link/proof.txt")
        member.size = 1
        archive.write_bytes((member.tobuf() + b"x").ljust(RECORDSIZE, b"\0"))
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": join(["tar", "-xf", str(archive), "-C", str(destination)])},
            "cwd": str(home),
        }
        link = destination / "link"
        for target, expected in ((None, False), (inside, False), (outside, True)):
            if link.is_symlink():
                link.unlink()
            if target is not None:
                link.symlink_to(target, target_is_directory=True)
            for role in ("qa", "reviewer"):
                if bool(no_code_edits.deny_reason(payload, role, home)) != expected:
                    return False
        return True
