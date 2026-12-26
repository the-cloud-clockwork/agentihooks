"""Live check that the released controller image build takes herdr from the registry copy."""

from scripts.feature_checks.pages_from_home import REPO, read

DOCKERFILE = f"https://raw.githubusercontent.com/{REPO}/main/Dockerfile"
INSTALL = "worker_image.py install --tool herdr "
COPY = "--copies ghcr.io/the-cloud-clockwork/agentihooks-worker-base"


def released() -> bool:
    """Whether every line of the released Dockerfile that installs herdr names the registry copy."""
    lines = [line for line in read(DOCKERFILE).splitlines() if INSTALL in line]
    return bool(lines) and all(line.endswith(f" {COPY}") for line in lines)
