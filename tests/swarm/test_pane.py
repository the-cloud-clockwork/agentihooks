from pathlib import Path

import pytest

from scripts.swarm.pane import selection_prompt, typed_input


@pytest.mark.parametrize("arrow", ["❯", "›", "→", ">"])
@pytest.mark.parametrize("footer", ["Enter to confirm", "Press Enter to select", "ENTER to continue · Esc to cancel"])
def test_selection_prompts(arrow, footer):
    text = f"Do you trust the files in this folder?\n{arrow} 1. Yes\n  2. No\n{footer}"
    assert selection_prompt(text) == "Do you trust the files in this folder?"


def test_real_import_capture_with_ansi():
    capture = (Path(__file__).parents[1] / "fixtures/swarm/claude-import-prompt.txt").read_text()
    assert selection_prompt(f"\x1b[32m{capture}\x1b[0m") == "Allow external CLAUDE.md file imports?"


def test_selection_dialog_can_have_a_cancel_footer_after_confirmation():
    text = "Do you trust the files in this folder?\n❯ 1. Yes\n  2. No\nEnter to confirm\nEsc to cancel"
    assert selection_prompt(text) == "Do you trust the files in this folder?"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Working on code\n› Ask Codex to do anything",
        "Do you trust this folder?\n  1. Yes\nEnter to confirm",
        "Do you trust this folder?\n❯ Yes\nWorking",
        "❯ Yes\nEnter to confirm",
        "Old prompt?\n❯ Yes\nEnter to confirm\nRunning a tool",
    ],
)
def test_non_dialog_content_is_not_waiting(text):
    assert selection_prompt(text) == ""


@pytest.mark.parametrize(
    ("capture", "title"),
    [
        ("claude-trust-prompt.txt", "Quick safety check: Is this a project you created or one you trust?"),
        ("codex-update-prompt.txt", "Update available · 0.160.0 → 0.160.1"),
        ("codex-idle-composer.txt", ""),
    ],
)
def test_real_startup_captures(capture, title):
    assert selection_prompt((Path(__file__).parents[1] / "fixtures/swarm" / capture).read_text()) == title


@pytest.mark.parametrize(
    ("text", "title"),
    [
        ("Update ready\nnotes here\n› 1. Update\n  2. Skip\nenter continue · esc skip", "Update ready"),
        ("banner\n\nUpdate ready\nnotes\n\n\n› 1. Update\nPress enter to continue", "Update ready"),
        ("Trust it? (see the guide)\n❯ Yes\nEnter to confirm", "Trust it?"),
    ],
)
def test_prompt_without_a_question_line_is_titled_by_its_paragraph(text, title):
    assert selection_prompt(text) == title


def test_a_question_line_keeps_every_question_up_to_the_last_mark():
    assert selection_prompt("Is it yours? Do you trust it? (guide)\n❯ Yes\nEnter to confirm") == (
        "Is it yours? Do you trust it?"
    )


def test_heading_without_a_choice_line_is_empty():
    from scripts.swarm.pane import _heading

    assert _heading(["Update ready", "notes", "", "plain text"]) == ""


RULE = "\x1b[0m\x1b[38;2;136;136;136m" + "─" * 40
ECHO = (
    "\x1b[38;2;153;153;153m\x1b[48;2;55;55;55m❯ \x1b[0m\x1b[38;2;255;255;255m\x1b[48;2;55;55;55mhow is the swarm\x1b[0m"
)
STATUS = "  \x1b[38;2;153;153;153m25% | Opus 5.5\x1b[0m\n  ⏵⏵ bypass permissions on"


def claude(*box):
    return "\n".join([ECHO, "", "  The swarm runs four agents.", "", RULE, *box, RULE, STATUS])


@pytest.mark.parametrize(
    "capture, typed",
    [
        (claude("❯\xa0"), ""),
        (claude('❯\xa0\x1b[2mTry "fix lint errors"\x1b[0m'), ""),
        (claude("❯\xa0wait, pause the"), "wait, pause the"),
        (claude("❯\xa0\x1b[38;2;255;255;255mfirst line\x1b[0m", "  second line"), "first line\nsecond line"),
        (claude("❯\xa0", "  still typing"), "still typing"),
        ("Working on code\n› \x1b[2mAsk Codex to do anything\x1b[0m\n  100% context left", ""),
        ("Working on code\n› stop after this\n  100% context left", "stop after this"),
        ("", ""),
        ("  The swarm runs four agents.", ""),
        ("❯ \x1b[2mhint\x1b[22mtyped", "typed"),
        ("❯ \x1b[2mhint\x1b[mtyped", "typed"),
        ("❯ \x1b[38;5;2mgreen\x1b[0m", "green"),
        ("❯ \x1b[48;5;2mshaded\x1b[0m", "shaded"),
        ("❯ \x1b[58;2;1;2;3munderlined\x1b[0m", "underlined"),
        ("❯ \x1b[1;2mbold hint\x1b[0m", ""),
        ("❯ \x1b[2mhint\x1b[0mtyped", "typed"),
        ("❯ \x1b[1;38;5;2mbold green\x1b[0m", "bold green"),
        ("❯ \x1b[38;5;9;2mhint\x1b[0m", ""),
        ("❯ \x1b[38;2;1;1;1;2mhint\x1b[0m", ""),
        ("❯ typed\x1b[2m hint\x1b[38;5;9m still hint\x1b[0m", "typed"),
        ("❯ typed\x1b[2m hint", "typed"),
        ("❯ \x1b[?25ltyped", "typed"),
        ("❯ \x1b[38mcut short", "cut short"),
        ("❯ \x1b[38;5mcut short", "cut short"),
        ("❯ \x1b[38;2;1mcut short", "cut short"),
        ("❯ pick a › b", "pick a › b"),
        ("❯ typed\x1b[2m hint\n" + RULE + "\nstatus\x1b[0m", "typed"),
    ],
)
def test_typed_input_is_the_text_on_the_last_input_line_without_dim_hints(capture, typed):
    assert typed_input(capture) == typed


@pytest.mark.feature("master-login-limit-recovery")
@pytest.mark.parametrize(
    "text",
    [
        "Login reached its time limit · Please run /login",
        "  ⎿  Login reached its time limit · Please run /login",
        "\x1b[1mLogin reached its time limit · Please run /login\x1b[0m",
        "Login reached its time limit · Please run /login   ",
    ],
)
def test_login_limit_reports_the_claude_login_texts(text: str) -> None:
    from scripts.swarm.pane import login_limit

    assert login_limit("claude", f"● {text}\n\n" + RULE + "\n❯ \n" + RULE + "\n") != ""


@pytest.mark.feature("master-login-limit-recovery")
@pytest.mark.parametrize(
    ("harness", "text"),
    [
        ("claude", "API Error: 529 overloaded"),
        ("claude", "● Done, the login code is merged\n❯ \n"),
        ("claude", "● The old master said Login reached its time limit · Please run /login at four\n❯ \n"),
        ("claude", "● master@a-1 showed a Claude login that reached its time limit\n❯ \n"),
        ("codex", "Login reached its time limit · Please run /login"),
    ],
)
def test_login_limit_ignores_other_text_and_harnesses(harness: str, text: str) -> None:
    from scripts.swarm.pane import login_limit

    assert login_limit(harness, text) == ""


@pytest.mark.feature("master-login-limit-recovery")
def test_login_limit_ignores_an_old_error_far_above_the_latest_lines() -> None:
    from scripts.swarm.pane import login_limit

    recovered = "● Login reached its time limit · Please run /login\n" + "● working on the ledger\n" * 20 + "❯ \n"
    assert login_limit("claude", recovered) == ""


@pytest.mark.parametrize(
    "text",
    [
        "Login expired · Please run /login",
        "  ⎿  Login expired · Please run /login",
        "\x1b[1mLogin expired · Please run /login\x1b[0m",
    ],
)
@pytest.mark.feature("login-expired-screen-healed")
def test_login_expired_reports_the_claude_line_as_the_whole_last_reply(text: str) -> None:
    from scripts.swarm.pane import login_expired, login_limit

    shown = f"● {text}\n\n" + RULE + "\n❯ \n" + RULE + "\n"
    assert login_expired("claude", shown) == "Login expired · Please run /login"
    assert login_limit("claude", shown) == ""


@pytest.mark.parametrize(
    ("harness", "text"),
    [
        ("claude", "● The slave said Login expired · Please run /login an hour ago\n❯ \n"),
        ("claude", "● Login expired · Please run /login\n" + "● working on the ledger\n" * 3 + "❯ \n"),
        ("claude", "● Login reached its time limit · Please run /login\n❯ \n"),
        ("codex", "● Login expired · Please run /login\n❯ \n"),
    ],
)
@pytest.mark.feature("login-expired-screen-healed")
def test_login_expired_ignores_other_text_an_older_reply_and_other_harnesses(harness: str, text: str) -> None:
    from scripts.swarm.pane import login_expired

    assert login_expired(harness, text) == ""


@pytest.mark.feature("login-expired-screen-healed")
def test_login_expired_names_the_revoked_line_as_the_whole_last_reply_of_a_claude_session() -> None:
    from scripts.swarm.pane import login_expired, login_limit

    line = "OAuth token revoked · Please run /login"
    box = "\n\n" + RULE + "\n❯ \n" + RULE + "\n"
    assert login_expired("claude", f"● {line}{box}") == line
    assert login_limit("claude", f"● {line}{box}") == ""
    assert login_expired("claude", f"● The master said {line} at nine{box}") == ""
    assert login_expired("claude", f"● {line}\n● Back on the ledger{box}") == ""
    assert login_expired("codex", f"● {line}{box}") == ""


FOOTER = [
    "  ⏵⏵ bypass permissions on (shift+tab to cycle)",
    "  ● opus · high effort",
    *[f"  status line {n}: dev, opus, 42 percent" for n in range(14)],
]


@pytest.mark.feature("master-login-limit-recovery")
def test_login_limit_reads_the_last_reply_above_the_input_box_whatever_the_footer() -> None:
    from scripts.swarm.pane import login_limit

    error = "Login reached its time limit · Please run /login"
    pane = "\n".join([ECHO, "", f"  ⎿  {error}", "", RULE, "❯ ", RULE, *FOOTER])
    assert login_limit("claude", pane) == error


@pytest.mark.feature("master-login-limit-recovery")
@pytest.mark.parametrize(
    "reply",
    [
        ["● The old master showed this error:", "    Login reached its time limit · Please run /login"],
        ["● Login reached its time limit · Please run /login", "", "● Logged in again and back on the ledger"],
    ],
    ids=["indented-quote", "later-reply"],
)
def test_login_limit_ignores_a_quote_or_an_earlier_reply(reply: list[str]) -> None:
    from scripts.swarm.pane import login_limit

    assert login_limit("claude", "\n".join([ECHO, "", *reply, "", RULE, "❯ ", RULE, *FOOTER])) == ""
