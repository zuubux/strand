"""Reality-check contradiction detection (COG-1): query specs vs. stored attribute edges."""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from strand.common import PERSONALITY_ARCHETYPES
from strand.resolver_index import Edge, Entity, _clean

_ATTRIBUTE_KEYWORDS = frozenset(
    {"equipped", "runs", "model", "spec", "color", "type", "engine", "transmission", "os", "arch", "version"}
)
# COG-1 contradiction categories: (regex, canonical class of a match). Matches are case-insensitive
# and token-bounded, so "v8" never fires inside "rev8" and "auto" only counts as a gearbox when
# followed by transmission/gearbox (a bare "auto repair" is not a spec claim).
_SPEC_CATEGORIES: tuple[tuple[re.Pattern[str], Callable[[re.Match[str]], str]], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), label)
    for pattern, label in (
        (r"(?<!\w)(\d{1,2})[- ]speed(?!\w)", lambda m: m.group(1)),
        (
            r"(?<!\w)(?:manual|automatic|auto(?=[- ](?:transmission|gearbox|trans)\b))(?!\w)",
            lambda m: "manual" if m.group(0).casefold() == "manual" else "automatic",
        ),
        (r"(?<!\w)(?:[vi]|inline[- ]?)(6|8|10|12)(?!\w)", lambda m: m.group(1)),
        (r"(?<!\w)(intel|amd|arm)(?!\w)", lambda m: m.group(1).casefold()),
        (r"(?<!\w)(fedora|ubuntu|debian)(?!\w)", lambda m: m.group(1).casefold()),
        (
            r"(?<!\w)(diesel|petrol|gasoline)(?!\w)",
            lambda m: "diesel" if m.group(1).casefold() == "diesel" else "petrol",
        ),
    )
)


@dataclass(frozen=True, slots=True)
class Discrepancy:
    """A query token that contradicts a stored attribute edge of a matched entity."""

    entity: str
    relation: str
    target: str
    token: str


def _spec_classes(text: str) -> list[tuple[int, str, str]]:
    """Per category index: (category, class label, matched text) for the first match of each class."""
    found: list[tuple[int, str, str]] = []
    for index, (pattern, label) in enumerate(_SPEC_CATEGORIES):
        seen: set[str] = set()
        for m in pattern.finditer(text):
            klass = label(m)
            if klass not in seen:
                seen.add(klass)
                found.append((index, klass, m.group(0)))
    return found


def _is_attribute_relation(relation: str) -> bool:
    rel = relation.casefold()
    return rel.startswith("has_") or bool(_ATTRIBUTE_KEYWORDS & set(re.split(r"[^a-z0-9]+", rel)))


def detect_discrepancies(entities: Iterable[Entity], edges: Iterable[Edge], query: str) -> list[Discrepancy]:
    """COG-1: attribute edges whose target (name + summary) contradicts a spec claimed in `query`.

    A category conflicts only when the stored fact and the query both state a value in it and
    share none ("manual transmission fluid" vs a stored 6-speed Manual is consistent).
    """
    by_id = {e.id: e for e in entities if e.archetype not in PERSONALITY_ARCHETYPES}
    claimed = _spec_classes(query)
    if not claimed:
        return []
    found: list[Discrepancy] = []
    for edge in edges:
        source, target = by_id.get(edge.source_id), by_id.get(edge.target_id)
        if source is None or target is None or not _is_attribute_relation(edge.relation):
            continue
        stored = _spec_classes(f"{target.name} {target.summary}")
        for index in dict.fromkeys(i for i, _, _ in stored):
            held = {k for i, k, _ in stored if i == index}
            asked = [(k, text) for i, k, text in claimed if i == index]
            if asked and not held & {k for k, _ in asked}:
                item = Discrepancy(_clean(source.name), _clean(edge.relation), _clean(target.name), _clean(asked[0][1]))
                if item not in found:
                    found.append(item)
    return found

