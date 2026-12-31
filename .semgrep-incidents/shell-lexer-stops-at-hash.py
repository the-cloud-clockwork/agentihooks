import shlex


def stops_at_the_sign(command: str) -> list[str]:
    # ruleid: shell-lexer-stops-at-hash
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    return list(lexer)


def read_without_a_name(command: str) -> list[str]:
    # ruleid: shell-lexer-stops-at-hash
    return list(shlex.shlex(command, posix=True, punctuation_chars=True))


def names_another_sign(command: str) -> list[str]:
    # ruleid: shell-lexer-stops-at-hash
    lexer = shlex.shlex(command, posix=True)
    lexer.commenters = "#"
    return list(lexer)


def reads_past_the_sign(command: str) -> list[str]:
    # ok: shell-lexer-stops-at-hash
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    return list(lexer)


def sets_three_at_once(command: str) -> list[str]:
    # ok: shell-lexer-stops-at-hash
    lexer = shlex.shlex(command, posix=True, punctuation_chars="();<>|&\n")
    lexer.whitespace_split, lexer.whitespace, lexer.commenters = True, " \t\r", ""
    return list(lexer)


def sets_it_by_name(command: str) -> list[str]:
    # ok: shell-lexer-stops-at-hash
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    setattr(lexer, "commenters", "")
    return list(lexer)
