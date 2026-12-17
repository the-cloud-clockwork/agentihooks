from pathlib import Path


def _disclosure_skills_bad(below: dict[str, Path], layers: dict[str, Path], above: dict[str, Path]) -> dict[str, Path]:
    # ruleid: profile-disclosure-plugin-skills-in-index
    return {**below, **layers, **above}


def _disclosure_skills_good(
    below: dict[str, Path], layers: dict[str, Path], above: dict[str, Path], front: list[str]
) -> dict[str, Path]:
    # ok: profile-disclosure-plugin-skills-in-index
    return {**{name: path for name, path in below.items() if name in front}, **layers, **above}
