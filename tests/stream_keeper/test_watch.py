from scripts.stream_keeper import watch

A, B, C = "nats-0", "nats-1", "nats-2"


def held(leader: str, last: int, replicas: list[dict[str, object]] | None = None) -> dict[str, object]:
    return {
        "name": "KV_kept",
        "config": {"num_replicas": 3},
        "state": {"messages": 5, "first_seq": 1, "last_seq": last},
        "cluster": {"raft_group": "S-R3F-one", "leader": leader, "replicas": replicas or []},
    }


def test_a_stream_is_led_when_the_server_it_names_says_so_itself_and_a_copy_waits_when_its_group_is_paused() -> None:
    waits = {"S-R3F-one": {"paused": True, "applied": 0, "committed": 9}}
    stands = {"S-R3F-one": {"paused": False, "applied": 9, "committed": 9}}

    none = watch.joined(
        {A: (C, {("$G", "KV_kept"): held("", 14)}, waits), B: (C, {("$G", "KV_kept"): held("", 9)}, stands)}
    )

    stream = none.streams["KV_kept"]
    assert (stream.leader, stream.account, stream.wanted, none.meta_leader) == ("", "$G", 3, C)
    assert stream.copies == (watch.Copy(A, 5, 1, 14, True, 0, 9), watch.Copy(B, 5, 1, 9, False, 9, 9))
    assert [one.waiting for one in stream.copies] == [True, False]
    assert stream.holders == (A, B)

    late = [{"name": A, "current": False}, {"name": C, "current": True}]
    led = watch.joined(
        {A: (C, {("$G", "KV_kept"): held(B, 14)}, {}), B: (C, {("$G", "KV_kept"): held(B, 14, late)}, {})}
    )
    assert (led.streams["KV_kept"].leader, led.streams["KV_kept"].late) == (B, (A,))

    stale = watch.joined({A: (B, {("$G", "KV_kept"): held(B, 14)}, {}), C: (A, {}, {})})
    assert (stale.streams["KV_kept"].leader, stale.meta_leader) == ("", "")


def test_a_stream_carries_the_settings_its_servers_show_and_is_the_same_stream_whatever_they_are() -> None:
    view = watch.joined({A: (C, {("$G", "KV_kept"): held("", 14)}, {})})

    assert view.streams["KV_kept"].settings == {"num_replicas": 3}
    assert view.streams["KV_kept"] == watch.Stream("KV_kept", "$G", 3, (watch.Copy(A, 5, 1, 14),), history=True)


def test_a_copy_names_the_servers_its_group_counts_beside_its_own() -> None:
    counted = {"x1": {"name": C, "known": True}, "x0": {"name": A, "known": True}}
    group = {"S-R3F-one": {"paused": False, "applied": 9, "committed": 9, "peers": counted}}

    view = watch.joined({B: (C, {("$G", "KV_kept"): held("", 9)}, group)})

    assert view.streams["KV_kept"].copies == (watch.Copy(B, 5, 1, 9, False, 9, 9, (A, C)),)


def test_a_server_whose_page_does_not_answer_is_named_silent() -> None:
    view = watch.read({A: "http://127.0.0.1:9"})

    assert view == watch.View({}, "", (A,))
