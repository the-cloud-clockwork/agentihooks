from pathlib import Path


def _names(folder: Path) -> list[str]:
    return []


def snapshot(home: Path) -> dict[str, list[str]]:
    # ruleid: feature-hive-config-managed-artifacts
    rules = _names(home / "rules")
    # ruleid: feature-hive-config-managed-artifacts
    skills = _names(home / "skills")
    # ruleid: feature-hive-config-managed-artifacts
    profiles = _names(home / "profiles")
    return {"rules": rules, "skills": skills, "profiles": profiles}


def managed(collector: dict[str, list[str]]) -> dict[str, list[str]]:
    # ok: feature-hive-config-managed-artifacts
    return collector
