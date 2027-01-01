from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from hooks.classifier.api import KEY_VAR

DEFAULT_MODELS = ("liquid-d1", "jev-1.13")
MODEL_CONTEXT_TOKENS = {
    "liquid-d1": 32_768,
    "jev-1.13": 32_768,
}
TOKENS_PER_SECOND = 7_000
MAX_TIMEOUT_S = 30.0
START_LIMIT_S = 2.0
START_LATE_TTL_S = 10.0
GATEWAY_ALONE: dict[str, Any] = {"fallbacks": (), "limit_s": START_LIMIT_S}


@dataclass(frozen=True)
class Settings:
    url: str
    models: tuple
    timeout_s: float
    down_ttl_s: float


def load() -> Settings:
    models = os.environ.get("AGENTIHOOKS_CLASSIFIER_MODELS", "")
    return Settings(
        url=os.environ.get("AGENTIHOOKS_CLASSIFIER_URL", "").strip(),
        models=tuple(m.strip() for m in models.split(",") if m.strip()) or DEFAULT_MODELS,
        timeout_s=float(os.environ.get("AGENTIHOOKS_CLASSIFIER_TIMEOUT_S", "5")),
        down_ttl_s=float(os.environ.get("AGENTIHOOKS_CLASSIFIER_DOWN_TTL_S", "120")),
    )


def budget(settings: Settings, tokens: int) -> float:
    return max(settings.timeout_s, min(tokens / TOKENS_PER_SECOND, MAX_TIMEOUT_S))


def api_configured(settings: Settings) -> bool:
    return bool(settings.url and os.environ.get(KEY_VAR))
