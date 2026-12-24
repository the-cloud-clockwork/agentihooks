### Changed

- The three package manifestos and the package rules are condensed to pseudocode dense rules: every section number, rule, name, number and operator protected text stays, the rationale and history go.

### Added

- `scripts/doctrine_size.py` measures each package manifesto and rule; `tests/DOCTRINE_SIZE_BASELINE.json` holds the shrink only baseline and `tests/profiles/test_doctrine_size.py` refuses growth.
