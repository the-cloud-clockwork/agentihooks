import shlex


def words_with_comments(text: str) -> list[str]:
    # ruleid: compaction-gate-reads-shell-comments
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    return list(lexer)


def words_without_comments(text: str) -> list[str]:
    # ok: compaction-gate-reads-shell-comments
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    return list(lexer)
