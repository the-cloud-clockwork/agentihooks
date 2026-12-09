# ruleid: feature-preparse-plugins-import-no-graded-module
from scripts import ci_leg_evidence


def pytest_configure(config: object) -> None:
    # ok: feature-preparse-plugins-import-no-graded-module
    from scripts import ci_leg_evidence
