from scripts.ci_lab import plant_proofs


def test_a_planted_test_passes() -> None:
    assert plant_proofs.CATALOG.name == "plants"
