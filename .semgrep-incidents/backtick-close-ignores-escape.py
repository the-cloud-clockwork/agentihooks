import re

BACKTICK = re.compile("`")


def closes_at_any_backtick(text: str, opened: re.Match[str]) -> int | None:
    # ruleid: backtick-close-ignores-escape
    close = BACKTICK.search(text, opened.end())
    return close.start() if close else None


def searches_the_rest_for_any_backtick(text: str, opened: re.Match[str]) -> bool:
    # ruleid: backtick-close-ignores-escape
    return re.search("`", text[opened.end() :]) is not None


def finds_any_backtick(text: str, opened: re.Match[str]) -> int:
    # ruleid: backtick-close-ignores-escape
    return text.find("`", opened.end())


def indexes_any_backtick(text: str, opened: re.Match[str]) -> int:
    # ruleid: backtick-close-ignores-escape
    return text.index("`", opened.end())


def closes_at_an_unescaped_backtick(text: str, opened: re.Match[str]) -> int | None:
    # ok: backtick-close-ignores-escape
    for tick in BACKTICK.finditer(text, opened.end()):
        before = text[opened.end() : tick.start()]
        if (len(before) - len(before.rstrip("\\"))) % 2 == 0:
            return tick.start()
    return None


def finds_a_parenthesis(text: str, opened: re.Match[str]) -> int:
    # ok: backtick-close-ignores-escape
    return text.find(")", opened.end())
