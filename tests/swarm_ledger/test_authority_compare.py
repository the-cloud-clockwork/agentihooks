"""One time proof: the scan before and after the change finds the same launches and readers."""

import warnings

from tests.swarm_ledger import authority_before, test_authority_context


def test_the_scan_finds_the_same_launches_and_readers_as_before() -> None:
    before, after = authority_before.source_calls(), test_authority_context.source_calls()
    launches = authority_before.child_launches(before)
    assert test_authority_context.child_launches(after) == launches
    wanted = test_authority_context.SECRET_READER
    readers = sorted(call for call in before if call[2] == wanted)
    assert sorted(call for call in after if call[2] == wanted) == readers
    warnings.warn(f"EQUAL launches={len(launches)} readers={len(readers)} calls={len(before)}", stacklevel=1)
