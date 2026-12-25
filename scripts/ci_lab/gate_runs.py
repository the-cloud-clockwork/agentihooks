"""The commit a gate run of dev grades."""

from scripts.ci_lab.manifests import Actions
from scripts.ci_lab.webhooks import gate_heads as heads

__all__ = ["Actions", "heads"]
