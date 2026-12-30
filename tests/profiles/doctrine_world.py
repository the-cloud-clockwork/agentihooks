"""A fixture chain for the progressive disclosure render: shared sections, rules, a numbered manifesto and skills."""

from pathlib import Path
from typing import Any

import pytest

from tests.test_profile_render import _commit, _write

SHARED = "## Baseline\n\nBASELINE MARKER\n\n## Security\n\nSECURITY FLOOR MARKER\n\n## Iconography\n\nICON MARKER\n"
BASE = "## Response Style\n\nSTYLE MARKER\n\n## Fleet\n\n```\n## not a heading\n```\n\nFLEET MARKER\n"
MANIFESTO = (
    "---\nroles: [engineer]\n---\n\n# Anton Core — CI Manifesto\n\nINTRO MARKER\n\n## 2. Code Only\n\nTWO MARKER\n\n"
    "## 2.1 Fast Lane\n\nTWO ONE MARKER\n\n### Sub\n\nSUB MARKER\n\n## 5. Non-Negotiables\n\nFIVE MARKER\n"
)
PYTHON_RULE = '---\ndescription: Rules for Python files\npaths:\n  - "**/*.py"\n---\n\nPYTHON RULE MARKER\n'
CREDENTIAL_RULE = "---\ndescription: Credential files stay closed\n---\n\n# Credential Files\n\nCREDENTIAL MARKER\n"
START = "disclosure:\n  start: [shared/security, profile/dc-base/response-style, ANTON-CORE-CI-MANIFESTO#5, rule/credentials]\n"
SKILLS = "disclosure:\n  skills: [swarm-engineer, eng-skill]\n"


@pytest.fixture
def doctrine_world(world: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    from hooks.context import profile_chain
    from hooks.doctrine import layers

    for name in ("CI_MANIFESTO_PATH", "MANIFESTOS_DIR", "CI_MANIFESTO_SKIP"):
        monkeypatch.delenv(name, raising=False)
    package = tmp_path / "package-features"
    _write(package / "rules" / "pkg-rule.md", "---\ndescription: A package rule\n---\n\nPACKAGE RULE MARKER\n")
    _write(package / "skills" / "pkg-skill" / "SKILL.md", "---\nname: pkg-skill\ndescription: A package skill\n---\n")
    _write(package / "skills" / "pkg-skill" / "scripts" / "run.sh", "#!/usr/bin/env bash\ntrue\n")
    monkeypatch.setattr(world["install"], "PACKAGE_FEATURES_DIR", package)
    monkeypatch.setattr(layers, "PACKAGE_FEATURES_DIR", package)
    roles = tmp_path / "package-roles"
    monkeypatch.setattr(profile_chain, "PACKAGE_ROLES", roles)
    _write(roles / "engineer" / "profile.yml", "name: engineer\n")
    _write(roles / "engineer" / "CLAUDE.md", "# Engineer Role\n\nPACKAGE ROLE MARKER\n")
    _write(roles / "engineer" / ".claude" / "rules" / "engineer-role.md", "ENGINEER ROLE RULE MARKER\n")
    swarm = "---\nname: swarm-engineer\ndescription: The engineer loop\n---\n"
    _write(roles / "engineer" / ".claude" / "skills" / "swarm-engineer" / "SKILL.md", swarm)
    bundle = world["bundle"]
    _write(bundle / ".claude" / "CLAUDE.md", SHARED)
    _write(bundle / ".claude" / "rules" / "python-files.md", PYTHON_RULE)
    _write(bundle / ".claude" / "rules" / "credentials.md", CREDENTIAL_RULE)
    _write(bundle / "manifestos" / "ANTON-CORE-CI-MANIFESTO.md", MANIFESTO)
    profiles = bundle / "profiles"
    _write(profiles / "dc-base" / "profile.yml", "name: dc-base\n")
    _write(profiles / "dc-base" / "CLAUDE.md", BASE)
    _write(profiles / "engineer" / "profile.yml", "name: engineer\nextends: [dc-base, package:engineer]\n")
    _write(profiles / "engineer" / "CLAUDE.md", "BUNDLE ENGINEER MARKER\n")
    _write(profiles / "engineer" / ".claude" / "rules" / "eng-bundle-rule.md", "ENG BUNDLE RULE MARKER\n")
    _write(profiles / "engineer" / ".claude" / "skills" / "eng-skill" / "SKILL.md", "---\nname: eng-skill\n---\n")
    _commit(bundle, "doctrine world")
    return {"bundle": bundle, "profiles": profiles, "roles": roles, "package": package}


def disclose(profiles: Path) -> None:
    """Declare the start set on the base profile and the front door skills on the role."""
    for name, key in (("dc-base", START), ("engineer", SKILLS)):
        manifest = profiles / name / "profile.yml"
        manifest.write_text(manifest.read_text() + key)
    _commit(profiles.parent, "disclose")
