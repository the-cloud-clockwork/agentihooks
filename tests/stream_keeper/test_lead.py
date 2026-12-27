from scripts.stream_keeper import lead, watch

A, B, C = "nats-0", "nats-1", "nats-2"


def stream(*copies: watch.Copy) -> watch.Stream:
    return watch.Stream("KV_kept", "$G", "S-R3F-one", 3, copies)


def waits(server: str, last: int = 14) -> watch.Copy:
    return watch.Copy(server, 5, 1, last, True, 0, 9)


def stands(server: str, last: int = 9) -> watch.Copy:
    return watch.Copy(server, 5, 1, last, False, 9, 9)


def test_only_the_waiting_copies_go_while_a_copy_with_records_can_lead() -> None:
    assert lead.order(stream(waits(C), stands(B), waits(A))) == ((A, C), True)


def test_every_copy_goes_when_all_wait_or_the_one_that_stands_is_empty() -> None:
    assert lead.order(stream(waits(A), waits(B), waits(C))) == ((A, B, C), False)
    assert lead.order(stream(waits(A), stands(B, 0), waits(C))) == ((A, B, C), False)
