from datetime import UTC, datetime, timedelta, timezone

import pytest

from scripts.swarm import order_limits

MADRID = timezone(timedelta(hours=1))
MORNING = datetime(2026, 12, 22, 9, 22, 12, tzinfo=UTC)
EVENING = datetime(2026, 12, 22, 17, 50, tzinfo=MADRID)
NIGHT = datetime(2026, 12, 21, 21, 15, 35, tzinfo=MADRID)
ORDER_OF_0922 = (
    "I want the artifact to be build right now prioritising this artifact. Build end to end right now today in dev.. "
    "track everywhere where it says that we canno do shit in dev and remove it too to avoid conflicts. I want that "
    "delivered in the next hour no prs just dev fuxking work fix the ckntradixtiosn all your recommendations are "
    "accepted.\n"
)
REMINDER_OF_1736 = (
    "You finish the items of my list. What are the tasks that you are working on right now? It's been way past the "
    "1 hour that I gave as a limit. At least 8 hours have passed\n"
)
PASTED_OF_21_DECEMBER = (
    '<pasted_content id="1d3f">\n'
    "At 11:32 UTC nothing has moved, so no item can be struck. The latest release is still 2.17.1527.\n\n"
    "  The test run for the release candidate on dev hasn't started any jobs yet. It's still queued behind the older "
    "dev runs on the shared runners, and a background watch is\n"
    "  waiting for it to finish. No builders are running, because every open item depends on this release.\n\n"
    "✻ Brewed for 26s · done 12:32 PM\n"
    '</pasted_content id="1d3f">\n\n\n'
    "whay da fuck is this happening???????????????????????? why studk has been the same ukcion message for like 3 "
    "fucking days!!!!\n"
)


@pytest.mark.feature("order-time-limits")
@pytest.mark.parametrize(
    ("words", "now", "at", "phrase"),
    [
        (ORDER_OF_0922, MORNING, datetime(2026, 12, 22, 10, 22, 12, tzinfo=UTC), "in the next hour"),
        (
            "how is the work going, i gavce an hour and no one respected it .....\n",
            datetime(2026, 12, 22, 11, 51, 1, tzinfo=UTC),
            datetime(2026, 12, 22, 12, 51, 1, tzinfo=UTC),
            "gavce an hour",
        ),
        (
            "all the 14 items must eb closed stroken for tomorrow 6 am ther eis no fucking exuses\n",
            NIGHT,
            datetime(2026, 12, 22, 5, 0, tzinfo=UTC),
            "for tomorrow 6 am",
        ),
        (
            "remmebr you have nly 6 more hours until all the fucking 14 items are stroked\n",
            datetime(2026, 12, 21, 23, 28, 32, tzinfo=UTC),
            datetime(2026, 12, 22, 5, 28, 32, tzinfo=UTC),
            "have nly 6 more hours",
        ),
    ],
)
def test_his_real_orders_are_caught_with_their_deadline_in_utc_and_the_words_that_set_it(
    words: str, now: datetime, at: datetime, phrase: str
) -> None:
    assert order_limits.caught(words, now) == order_limits.Limit(at, phrase)


@pytest.mark.feature("order-time-limits")
def test_a_reminder_of_the_hour_he_gave_counts_one_hour_from_now_and_the_hours_that_passed_set_no_limit() -> None:
    now = datetime(2026, 12, 22, 17, 36, 8, tzinfo=UTC)
    found = order_limits.caught(REMINDER_OF_1736, now)
    assert found == order_limits.Limit(datetime(2026, 12, 22, 18, 36, 8, tzinfo=UTC), "1 hour that I gave")


@pytest.mark.feature("order-time-limits")
@pytest.mark.parametrize(
    ("words", "minutes"),
    [
        ("in the next hour", 60),
        ("in the next 2 hours", 120),
        ("Within  An HOUR!!", 60),
        ("you have 30 minutes", 30),
        ("you have 1 hour", 60),
        ("you have 1,5 hours", 90),
        ("you have half an hour", 30),
        ("in 30 min", 30),
        ("in 30 minutes", 30),
        ("done in 30min", 30),
        ("ship it in 2h", 120),
        ("I gave an hour", 60),
        ("for the next 2 hours nothing else", 120),
        ("1 hour max", 60),
        ("en la próxima hora", 60),
        ("en una hora", 60),
        ("en 2 horas", 120),
        ("en media hora", 30),
        ("tienes 30 minutos", 30),
        ("en 30 minutos", 30),
        ("te di una hora", 60),
    ],
)
def test_a_typed_duration_counts_from_now_in_english_and_spanish(words: str, minutes: int) -> None:
    found = order_limits.caught(words, MORNING)
    assert found is not None
    assert found.at == MORNING + timedelta(minutes=minutes)


@pytest.mark.feature("order-time-limits")
@pytest.mark.parametrize(
    ("words", "now", "at"),
    [
        ("by 6 am", NIGHT, datetime(2026, 12, 22, 5, 0, tzinfo=UTC)),
        ("by 12 pm", NIGHT, datetime(2026, 12, 22, 11, 0, tzinfo=UTC)),
        ("by 18:30", EVENING, datetime(2026, 12, 22, 17, 30, tzinfo=UTC)),
        ("by 18:30", EVENING + timedelta(hours=1), datetime(2026, 12, 23, 17, 30, tzinfo=UTC)),
        ("before 6:30", EVENING, datetime(2026, 12, 22, 17, 30, tzinfo=UTC)),
        ("until 0:30", EVENING, datetime(2026, 12, 22, 23, 30, tzinfo=UTC)),
        ("by 6 pm utc", EVENING, datetime(2026, 12, 22, 18, 0, tzinfo=UTC)),
        ("tomorrow at 6am", NIGHT, datetime(2026, 12, 22, 5, 0, tzinfo=UTC)),
        ("by 6 a.m. tomorrow", datetime(2026, 12, 22, 1, 0, tzinfo=MADRID), datetime(2026, 12, 23, 5, 0, tzinfo=UTC)),
        ("para mañana a las 6", NIGHT, datetime(2026, 12, 22, 5, 0, tzinfo=UTC)),
        ("antes de las 6", EVENING, datetime(2026, 12, 22, 17, 0, tzinfo=UTC)),
        ("antes de las 6", datetime(2026, 12, 22, 3, 0, tzinfo=MADRID), datetime(2026, 12, 22, 5, 0, tzinfo=UTC)),
    ],
)
def test_a_typed_clock_time_is_read_in_the_zone_of_now_as_the_next_such_time_or_on_the_named_next_day(
    words: str, now: datetime, at: datetime
) -> None:
    found = order_limits.caught(words, now)
    assert found is not None
    assert found.at == at
    assert found.phrase == words


@pytest.mark.feature("order-time-limits")
@pytest.mark.parametrize(
    "words",
    [
        "",
        "Lessons dont fucking work mate",
        "At least 8 hours have passed",
        "for like 3 fucking days",
        "about every hour",
        "after one hour blocked",
        "gime the status of everything we done in the past 12 hours regarding master outage, slave shit, gdoc etx\n",
        PASTED_OF_21_DECEMBER,
        "you have had 2 hours",
        "it took a wasted hour",
        "in the next few hours",
        "in dev for 2 hours",
        "in 30x",
        "reviewed by 2 readers",
        "tomorrow 3 masters",
        "by 13 pm",
        "by 0 am",
        "by 25:00",
        "finish it by friday",
        "by the way it is late",
        "for tomorrow please",
        "by 6:75 am",
    ],
)
def test_words_without_a_limit_and_durations_that_describe_the_past_are_not_caught(words: str) -> None:
    assert order_limits.caught(words, MORNING) is None


@pytest.mark.feature("order-time-limits")
@pytest.mark.parametrize(
    "words",
    [
        "swarms have an internal flag but can be also in the swarm tab a tick “active” i can start a swarm but not mark "
        "it active for instance for only test but that will go into the SDLC quick in 8 hours, thats the first layer. if "
        "that flag active is checed then the swarm survices how I said",
        "Go full authority, I'm going back to aleep will check again in 8 hours leave notes about this checkpoint for the "
        "next time.",
        'that 70/50/20 is way too confusing. idk from where ar eyou gettinf that "5 hour limit" i already said it',
        "there is a 5 hour limit on every account",
        "new items have 8 hours to start working, then the archive",
        "a swarm nobody marked goes to the trash in 8 hours",
        "if nobody marks it active the swarm goes away in 8 hours",
        "it will be deleted within 30 days and merged in 8 hours",
        "la papelera se borra en 8 horas",
        "the archive is full, a dead item goes to the trash in 8 hours",
        "no hurry, 2 hours is fine",
        "a closed swarm is dead and the tick will remove it in 8 hours",
        "this is my quotas i have 100% in one that resets in 5h !!!",
        "many of them have over 2 hours. Why?",
        "why fucking 2 merge in one fucking hour ?",
        "Redis is off in 2 hours",
    ],
)
def test_a_time_that_describes_how_a_thing_behaves_sets_no_limit(words: str) -> None:
    assert order_limits.caught(words, MORNING) is None


@pytest.mark.feature("order-time-limits")
@pytest.mark.parametrize(
    ("words", "minutes", "phrase"),
    [
        ("we need to fucknig finish everything now man in the next 30 minutes", 30, "in the next 30 minutes"),
        (
            "This is a checkpoint to save. In 6 hours you must have everything fucking merged finished and released",
            360,
            "In 6 hours",
        ),
        ("everything about the morning order and let's ship it in the next 12 hours.", 720, "in the next 12 hours"),
        ("how to enhance by 100 this task and to deliver it in 1 hour", 60, "in 1 hour"),
        ("i need it now release now in the next 5 mins .. cancel what is running", 5, "in the next 5 mins"),
        ("I JUST WANT THAT FRONT END LOOKING GOOD FOR A PRESENTATINO I HAVE UN ONE HOUR", 60, "HAVE UN ONE HOUR"),
        ("yeah we need the hives in 8 hours wokring scheduling inside the hvies", 480, "in 8 hours"),
        ("That in an hour and a half, we have to be downscaled", 60, "in an hour"),
        ("this is what I want to find tomorrow morning in about 12 hours from now.", 720, "in about 12 hours"),
        ("again please we need to compelte in 10 hours our watshco delivery items", 600, "in 10 hours"),
        ("remmeber you have 10 hours to finish the tick work", 600, "have 10 hours"),
        ("dev is red, fix it in 30 minutes", 30, "in 30 minutes"),
        ("the hub is broken, fix the hub in 30 minutes", 30, "in 30 minutes"),
        ("the doc is wrong - write a new doc in 20 minutes", 20, "in 20 minutes"),
        ('tell them "finish it in 2 hours"', 120, "in 2 hours"),
        ("there are 8 items open, close them in 2 hours", 120, "in 2 hours"),
        ("this is a mess, clean it in one hour", 60, "in one hour"),
        ("how can we ship faster in 2 hours is incredible that so simple changes cannnot eb done", 120, "in 2 hours"),
        ("everything has to be merged in 2 hours", 120, "in 2 hours"),
        ("NATS must run on all hives in 2 hours", 120, "in 2 hours"),
        ("if you need more agents launch them but i want it done in 1 hour", 60, "in 1 hour"),
        ("when dev is green release it in 30 minutes", 30, "in 30 minutes"),
        ("you havent finished the doc, finish it in 2 hours", 120, "in 2 hours"),
        ("why is this not merged, merge it in 30 minutes", 30, "in 30 minutes"),
        ("I want the hives up and running on NATS with all tests green in 2 hours", 120, "in 2 hours"),
        ("quiero las hives funcionando con nats en 2 horas", 120, "en 2 horas"),
        ("move everything to NATS in 2 hours", 120, "in 2 hours"),
        ("restore the ledger in 1 hour", 60, "in 1 hour"),
        ("your agents have 1 hour", 60, "have 1 hour"),
        ("if we have to do it like that then i need to have it live in 1 hour", 60, "in 1 hour"),
        ("make sure we are completely finished with the refactor in 9 hours is mid night", 540, "in 9 hours"),
        ("I will come back in 9 hours I must see everything working", 540, "in 9 hours"),
        ("that needs to be on AWS immediately, like in less than 3 minutes", 3, "in less than 3 minutes"),
        ("you will work wiot me for a presentation I have in 1 hour- now open plauywright", 60, "in 1 hour"),
        ("finish it in 30 minutes", 30, "in 30 minutes"),
        ("hurry, one hour", 60, "hurry, one hour"),
        ("hurry up 30 min", 30, "hurry up 30 min"),
        ("I need this in 2 hours", 120, "in 2 hours"),
        ("i want all of it in 2 hours", 120, "in 2 hours"),
        ("do it in 2 hours", 120, "in 2 hours"),
        ("every item must be closed in 6 hours", 360, "in 6 hours"),
        ("you will have it merged in 2 hours", 120, "in 2 hours"),
        ("you still have 2 hours", 120, "have 2 hours"),
        ("fix the ledger, 1 hour max", 60, "1 hour max"),
        ("lo quiero terminado en 2 horas", 120, "en 2 horas"),
        ("the archive goes to the trash in 8 hours. ship that in 2 hours", 120, "in 2 hours"),
        ("everything goes to dev\nok in 30 minutes please", 30, "in 30 minutes"),
    ],
)
def test_a_time_he_sets_for_work_is_still_a_limit(words: str, minutes: int, phrase: str) -> None:
    assert order_limits.caught(words, MORNING) == order_limits.Limit(MORNING + timedelta(minutes=minutes), phrase)


@pytest.mark.feature("order-time-limits")
def test_the_first_limit_in_his_words_wins() -> None:
    first = order_limits.caught("you have 30 minutes, not until 6 pm", EVENING)
    second = order_limits.caught("by 6 pm, you have 30 minutes", EVENING)
    assert first == order_limits.Limit(datetime(2026, 12, 22, 17, 20, tzinfo=UTC), "have 30 minutes")
    assert second == order_limits.Limit(datetime(2026, 12, 22, 17, 0, tzinfo=UTC), "by 6 pm")


@pytest.mark.feature("order-time-limits")
def test_pasted_blocks_are_not_his_words_and_a_limit_inside_one_is_not_caught() -> None:
    typed = order_limits.typed_only(PASTED_OF_21_DECEMBER)
    assert "whay da fuck is this happening" in typed
    assert "Brewed" not in typed and "pasted_content" not in typed
    nested = 'a <pasted_content id="x">in <pasted_content id="y">q</pasted_content id="y"> z</pasted_content id="x"> b'
    assert order_limits.typed_only(nested).split() == ["a", "b"]
    assert order_limits.typed_only('kept <pasted_content id="u">never closed, you have 30 minutes') == "kept "
    words = '<pasted_content id="ab12">\nyou have 30 minutes\n</pasted_content id="ab12">\n\nen una hora'
    assert order_limits.caught(words, MORNING) == order_limits.Limit(MORNING + timedelta(hours=1), "en una hora")
