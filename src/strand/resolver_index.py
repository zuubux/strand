"""Resolver index: shared entity/edge rows, text folding and the cached lexical match index."""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from strand.common import aliases_of, clean_text
from strand.stopwords import FUNCTION_WORDS, is_stop_word

MIN_TOKEN_LENGTH = 3  # shortest whole-word token allowed in the token-overlap fallback
MODEL_TOKEN_LENGTH = 2  # shorter limit for letter+digit model tokens ("k2", "q1") in that fallback


@dataclass(frozen=True, slots=True)
class Entity:
    id: int
    name: str
    archetype: str
    summary: str
    origin: str = "user_explicit"
    confidence: float = 1.0
    access_count: int = field(default=0, compare=False)
    last_accessed_at: str | None = field(default=None, compare=False)
    created_at: str | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class Edge:
    id: int
    source_id: int
    target_id: int
    relation: str
    origin: str = "user_explicit"
    confidence: float = 1.0
    weight: float = field(default=1.0, compare=False)
    access_count: int = field(default=0, compare=False)
    last_accessed_at: str | None = field(default=None, compare=False)
    created_at: str | None = field(default=None, compare=False)

def _entity_from_row(row, prefix: str = "") -> Entity:
    """Build an Entity from a row; `prefix` selects the `source_`/`target_` columns of a subgraph row."""
    def col(name: str):
        return row[f"{prefix}{name}"]

    return Entity(
        col("id"),
        col("name"),
        col("archetype"),
        col("summary") or "",
        col("origin"),
        col("confidence"),
        col("access_count"),
        col("last_accessed_at"),
        col("created_at"),
    )


def _is_word_char(char: str) -> bool:
    return char.isalnum() or char == "_"


def _first_match(haystack: str, term: str) -> int:
    """Index of the first whole-word occurrence of `term` in `haystack`, else -1.

    Both arguments must already be casefolded. A word boundary is only enforced on
    a side where the term itself starts/ends with a word character, so names like
    "C++" still match before punctuation.
    """
    start = 0
    while (i := haystack.find(term, start)) != -1:
        end = i + len(term)
        before_ok = i == 0 or not _is_word_char(term[0]) or not _is_word_char(haystack[i - 1])
        after_ok = end == len(haystack) or not _is_word_char(term[-1]) or not _is_word_char(haystack[end])
        if before_ok and after_ok:
            return i
        start = i + 1
    return -1


def _fold(text: str) -> str:
    """Casefold and collapse every whitespace run (NBSP, tabs, newlines) to one space (OBS-RES-001)."""
    return " ".join(text.casefold().split())


def _aliases(raw_metadata: str | None) -> list[str]:
    """Aliases live in entity metadata as {"aliases": [...]}; tolerate anything else."""
    return aliases_of(raw_metadata)

def _clean(text: object) -> str:
    """Collapse all whitespace so every fact stays on a single line."""
    return clean_text(text)



@dataclass(frozen=True, slots=True)
class _Indexed:
    """One entity row with its match terms precomputed (PERF-RES-001)."""

    row: Any
    entity: Entity
    terms: tuple[str, ...]  # casefolded name + aliases for the exact tier
    tokens: tuple[str, ...]  # usable whole-word tokens for the fallback tier


@dataclass(frozen=True, slots=True)
class _Snapshot:
    """Immutable entity/alias index valid for one (write_version, data_version) key."""

    key: tuple[int, int] | None
    entries: tuple[_Indexed, ...]
    private_ids: frozenset[int]
    public: tuple[_Indexed, ...]


def _is_usable_token(token: str) -> bool:
    """Token-overlap eligibility: 3+ chars, or a 2-char letter+digit model token like "k2"."""
    if len(token) < MODEL_TOKEN_LENGTH or is_stop_word(token) or token in FUNCTION_WORDS:
        return False
    if len(token) >= MIN_TOKEN_LENGTH:
        return True
    return any(c.isalpha() for c in token) and any(c.isdigit() for c in token)


def _index_row(row) -> _Indexed:
    names = (row["name"], *_aliases(row["metadata"]))
    terms = tuple(
        _fold(t)
        for t in names
        if not (row["archetype"] == "concept" and len(t.split()) == 1 and is_stop_word(t))
        and t.strip()
    )
    tokens: list[str] = []
    for term in names:
        for w in term.split():
            token = w.casefold().strip(" \t\n.,;:!?\"'()[]{}")
            if _is_usable_token(token):
                tokens.append(token)
    return _Indexed(row, _entity_from_row(row), terms, tuple(dict.fromkeys(tokens)))


def _build_snapshot(key, rows, private_ids: frozenset[int]) -> _Snapshot:
    entries = tuple(_index_row(r) for r in rows)
    public = tuple(e for e in entries if e.entity.id not in private_ids)
    return _Snapshot(key, entries, private_ids, public)


def _lexical_hits(
    haystack: str, entries: Iterable[_Indexed]
) -> tuple[list[tuple[int, int, Entity]], list[tuple[int, int, Entity]], set[int]]:
    """Exact (name/alias) and token-overlap hits as (first position, id, entity), plus the ids with a
    strong match: an exact multi-word phrase or 2+ distinct matched terms/tokens (OBS-RES-001:
    "Keychron K2 Pro" is far more specific than a lone "Pro")."""
    hits: list[tuple[int, int, Entity]] = []
    token_hits: list[tuple[int, int, Entity]] = []
    phrase_ids: set[int] = set()
    for item in entries:
        found = [(p, t) for t in item.terms if (p := _first_match(haystack, t)) >= 0]
        if found:
            hits.append((min(p for p, _ in found), item.entity.id, item.entity))
            if len(found) >= 2 or any(" " in t for _, t in found):
                phrase_ids.add(item.entity.id)
    exact_ids = {h[1] for h in hits}
    for item in entries:
        if item.entity.id in exact_ids:
            continue
        positions = [
            m.start()
            for token in item.tokens
            if (m := re.search(rf"\b{re.escape(token)}\b", haystack)) is not None
        ]
        if positions:
            token_hits.append((min(positions), item.entity.id, item.entity))
            if len(positions) >= 2:
                phrase_ids.add(item.entity.id)
    return hits, token_hits, phrase_ids

