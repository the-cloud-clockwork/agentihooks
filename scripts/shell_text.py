import re
import shlex

COMMENT = re.compile(r"""(?<![^\s;|&()<>])(?:\\\n)*(#[^\n]*)|(?:\\.|'[^']*'|"(?:\\.|[^"\\])*")#*""", re.DOTALL)
QUOTE_SIGNS = str.maketrans("", "", "'\"\\")


def comments_apart(command: str) -> str:
    """The command with each comment on a line of its own and without quote signs, so no word behind a sign is lost."""
    return COMMENT.sub(lambda found: "\n" + found[1].translate(QUOTE_SIGNS) if found[1] else found[0], command)


def lexer(command: str, separators: str = "();<>|&") -> shlex.shlex:
    """A lexer that reads past every hash sign, as the shell runs what stands behind one glued to a word."""
    words = shlex.shlex(comments_apart(command), posix=True, punctuation_chars=separators)
    setattr(words, "whitespace_split", True)
    setattr(words, "commenters", "")
    if "\n" in separators:
        setattr(words, "whitespace", " \t\r")
    return words
