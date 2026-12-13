import subprocess

from scripts import dependency_environment


def _run_install() -> None:
    # ruleid: feature-private-dependency-auth
    subprocess.run(["uv", "tool", "install", "sample"])
    # ok: feature-private-dependency-auth
    subprocess.run(["uv", "tool", "install", "sample"], env=dependency_environment.install_environment())


def call() -> None:
    # ruleid: feature-private-dependency-auth
    subprocess.run(["uv", "pip", "install", "sample"])
    # ok: feature-private-dependency-auth
    subprocess.run(["uv", "pip", "install", "sample"], env=dependency_environment.install_environment())
