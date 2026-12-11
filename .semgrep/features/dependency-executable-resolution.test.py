import subprocess

from scripts import dependency_environment


def _run() -> None:
    # ruleid: feature-dependency-executable-resolution
    subprocess.run(["mmdc", "--help"])
    # ok: feature-dependency-executable-resolution
    subprocess.run(["mmdc", "--help"], env=dependency_environment.environment())


def unit() -> str:
    # ruleid: feature-dependency-executable-resolution
    return "Environment=PATH=%h/.local/bin:%h/.cargo/bin:/usr/local/bin:/usr/bin:/bin"


def managed_unit() -> str:
    # ok: feature-dependency-executable-resolution
    return f"Environment=PATH={dependency_environment.executable_path()}"
