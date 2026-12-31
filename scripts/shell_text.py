import re
import shlex

PIECES = re.compile(
    r"""(?<![^\s;|&()<>])(?P<opening>\\\n(?:\\\n)*(?:\#[^\n]*)?|\#[^\n]*)
    |(?P<escaping>\$'(?:\\.|[^'\\])*')\#*
    |(?:\\.|\$\$|'[^']*'|"(?:\\.|[^"\\])*")\#*""",
    re.DOTALL | re.VERBOSE,
)
ESCAPED = re.compile(r"\\.", re.DOTALL)
QUOTE_SIGNS = str.maketrans("", "", "'\"\\")


def _readable(found: re.Match[str]) -> str:
    if opening := found["opening"]:
        _, sign, comment = opening.partition("#")
        return f"\n#{comment.translate(QUOTE_SIGNS)}" if sign else opening
    return ESCAPED.sub("", found[0]) if found["escaping"] else found[0]


def comments_apart(command: str) -> str:
    """The command with each comment on a line of its own, and no quote sign left that shlex pairs unlike the shell."""
    return PIECES.sub(_readable, command) if "#" in command else command


def lexer(command: str, separators: str = "();<>|&") -> shlex.shlex:
    """A lexer that reads past every hash sign, as the shell runs what stands behind one glued to a word."""
    words = shlex.shlex(comments_apart(command), posix=True, punctuation_chars=separators)
    setattr(words, "whitespace_split", True)
    setattr(words, "commenters", "")
    if "\n" in separators:
        setattr(words, "whitespace", " \t\r")
    return words
