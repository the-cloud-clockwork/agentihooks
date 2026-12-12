from unittest.mock import call, patch

import pytest

from scripts.inbox.seats import Occupancy, SeatRegistry

pytestmark = pytest.mark.unit


@pytest.mark.feature("handoff-observe-occupants")
def test_occupants_batches_distinct_addresses_and_preserves_decoding() -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    seats = SeatRegistry(redis)
    redis.hset(seats.key("eng-1@sw"), mapping={"occupant": "first", "generation": 7})
    redis.hset(seats.key("eng-2@sw"), mapping={"occupant": "second", "generation": 13})
    pipe = redis.pipeline(transaction=False)
    with (
        patch.object(redis, "pipeline", return_value=pipe) as factory,
        patch.object(pipe, "hgetall", wraps=pipe.hgetall) as reads,
        patch.object(redis, "hgetall", side_effect=AssertionError("unbatched seat read")),
    ):
        result = seats.occupants(iter(["eng-2@sw", "missing@sw", "eng-1@sw", "eng-2@sw"]))
    assert result == {
        "eng-2@sw": Occupancy("second", 13),
        "missing@sw": Occupancy("", 0),
        "eng-1@sw": Occupancy("first", 7),
    }
    factory.assert_called_once_with(transaction=False)
    assert reads.call_args_list == [
        call(seats.key("eng-2@sw")),
        call(seats.key("missing@sw")),
        call(seats.key("eng-1@sw")),
    ]


@pytest.mark.feature("handoff-observe-occupants")
def test_occupants_does_not_open_a_pipeline_for_an_empty_input() -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    with patch.object(redis, "pipeline", side_effect=AssertionError("empty batch")):
        assert SeatRegistry(redis).occupants(iter([])) == {}
