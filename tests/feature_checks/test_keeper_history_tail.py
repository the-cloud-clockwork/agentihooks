from collections.abc import Sequence

import pytest
from nats.aio.client import Client

from scripts.stream_keeper import mend
from scripts.swarm import fresh_proof


@pytest.mark.feature("keeper-history-tail-fresh-session-proof")
def test_the_registered_check_mends_a_kept_tail_and_restores_its_boundaries() -> None:
    original = mend.at, mend.put_next

    assert fresh_proof.CHECKS["keeper-history-tail"]()
    assert (mend.at, mend.put_next) == original


@pytest.mark.feature("keeper-history-tail-fresh-session-proof")
def test_the_check_refuses_tail_records_written_in_reverse_order(monkeypatch: pytest.MonkeyPatch) -> None:
    write_wave = mend.write_wave

    async def reversed_wave(
        live: Client,
        copy: Client,
        stream: str,
        wave: Sequence[tuple[int, str]],
        last: dict[str, int],
        raced: set[str],
        again: tuple[int, float],
    ) -> mend.Written:
        return await write_wave(live, copy, stream, tuple(reversed(wave)), last, raced, again)

    monkeypatch.setattr(mend, "write_wave", reversed_wave)

    assert not fresh_proof.CHECKS["keeper-history-tail"]()
