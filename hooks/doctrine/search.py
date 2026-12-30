import math
import re
from collections import Counter
from collections.abc import Collection, Mapping

from hooks.doctrine import slicer
from hooks.doctrine.schema import Doctrine, Section

WORD = re.compile(r"[a-z0-9]+")
K1, B = 1.2, 0.75


def tokenize(text: str) -> list[str]:
    return WORD.findall(text.casefold())


def rank(texts: Mapping[str, str], query: str) -> list[tuple[str, float]]:
    counts = {key: Counter(tokenize(text)) for key, text in texts.items()}
    sizes = {key: count.total() for key, count in counts.items()}
    average = sum(sizes.values()) / len(sizes) if sizes else 0.0
    scores: dict[str, float] = {}
    for word in dict.fromkeys(tokenize(query)):
        holding = [key for key, count in counts.items() if word in count]
        weight = math.log(1 + (len(counts) - len(holding) + 0.5) / (len(holding) + 0.5))
        for key in holding:
            times = counts[key][word]
            length = K1 * (1 - B + B * sizes[key] / average)
            scores[key] = scores.get(key, 0.0) + weight * times * (K1 + 1) / (times + length)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def _text(key: str, section: Section, doctrine: Doctrine) -> str:
    if section.text:
        return section.text
    if section.path is not None:
        return section.path.read_text()
    owner = section.document or next(
        (name for name in sorted(doctrine.documents, key=len, reverse=True) if key.startswith(f"{name}.")), ""
    )
    document = doctrine.documents.get(owner)
    if document is None or document.path is None:
        return ""
    return slicer.slice(document.path.read_text(), section.heading or key.removeprefix(f"{owner}."), 0)


def scored(doctrine: Doctrine, query: str, roles: Collection[str], limit: int) -> list[tuple[str, str, float]]:
    if limit <= 0 or not tokenize(query):
        return []
    selected = set(roles)
    visible = {
        key: section
        for key, section in {**doctrine.sections, **doctrine.rules}.items()
        if not section.roles or selected.intersection(section.roles)
    }
    texts = {
        key: f"{section.title} {section.digest} {_text(key, section, doctrine)}" for key, section in visible.items()
    }
    texts.update({key: entry.text for key, entry in doctrine.kernel.items()})
    titles = {key: section.title or key for key, section in visible.items()}
    return [(key, titles.get(key, key), score) for key, score in rank(texts, query)[:limit]]


def search(doctrine: Doctrine, query: str, roles: Collection[str], limit: int) -> list[tuple[str, str]]:
    return [(key, title) for key, title, _ in scored(doctrine, query, roles, limit)]
