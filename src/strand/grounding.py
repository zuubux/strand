"""Grounding and validation of extractions: drop noise, clamp model provenance, validate edges."""

import re
from collections.abc import Awaitable, Callable
from typing import Any

from .common import MODEL_CONFIDENCE
from .sanitize import is_secret_token
from .stopwords import is_filler_name, is_valid_entity_name

# An extraction is a dict: {"entities": [{"name", "archetype"?, "summary"?}],
# "edges": [{"source", "target", "relation", "weight"?}], "summary": str}. Entities and
# edges may also carry "origin" and "confidence"; when absent they are treated as
# model_inferred at MODEL_CONFIDENCE so unattributed extractions never override user facts.
Extraction = dict[str, Any]
Extractor = Callable[[str, str], Extraction | Awaitable[Extraction]]

USER_ORIGIN = "user_explicit"
MODEL_ORIGIN = "model_inferred"
USER_CONFIDENCE = 1.0


def _clamp_model_item(item: dict[str, Any]) -> dict[str, Any]:
    """Copy of an assistant-emitted item forced to model_inferred at <= MODEL_CONFIDENCE."""
    try:
        confidence = float(item.get("confidence", MODEL_CONFIDENCE))
    except (TypeError, ValueError):
        confidence = MODEL_CONFIDENCE
    if confidence != confidence:  # NaN
        confidence = MODEL_CONFIDENCE
    return {**item, "origin": MODEL_ORIGIN, "confidence": min(MODEL_CONFIDENCE, max(0.0, confidence))}


def _significant_tokens(text: str) -> set[str]:
    """Casefolded significant words of `text` (length >= 2, no stop-words or filler)."""
    tokens = (t.rstrip(".-").casefold() for t in re.findall(r"\w[\w\-.#+]*", text or ""))
    return {t for t in tokens if len(t) >= 2 and not is_filler_name(t)}


def _is_grounded(name: str, query_tokens: set[str]) -> bool:
    """A name is grounded when it is not filler and shares a significant token with the user's turn."""
    return not is_filler_name(name) and bool(_significant_tokens(name) & query_tokens)


def ground_extraction(extraction: Extraction, query: str) -> Extraction:
    """Drop model-inferred noise: filler names and entities the user's turn never touches.

    User-asserted items always survive. A model-inferred entity survives when it is grounded
    in `query`, or when it is linked by a surviving edge to a grounded/user entity (so
    "Marcus manages Atlas" keeps Atlas after "Tell me about Marcus"). Edges need at least one
    grounded endpoint and no filler endpoint; entities left over are discarded.
    """
    query_tokens = _significant_tokens(query)

    def trusted(item: dict[str, Any]) -> bool:
        return item.get("origin") == USER_ORIGIN

    entities = [e for e in extraction.get("entities") or [] if isinstance(e, dict)]
    anchors = {
        str(e.get("name", "")).strip()
        for e in entities
        if trusted(e) or _is_grounded(str(e.get("name", "")).strip(), query_tokens)
    }
    kept_edges = []
    for edge in extraction.get("edges") or []:
        if not isinstance(edge, dict):
            continue
        ends = (str(edge.get("source", "")).strip(), str(edge.get("target", "")).strip())
        if trusted(edge) or (
            not any(is_filler_name(n) for n in ends)
            and any(n in anchors or _is_grounded(n, query_tokens) for n in ends)
        ):
            kept_edges.append(edge)
    linked = {n for e in kept_edges for n in (str(e.get("source", "")).strip(), str(e.get("target", "")).strip())}
    kept_entities = [
        e for e in entities if trusted(e) or str(e.get("name", "")).strip() in anchors | linked
    ]
    kept_entities = [e for e in kept_entities if trusted(e) or not is_filler_name(str(e.get("name", "")))]
    return {**extraction, "entities": kept_entities, "edges": kept_edges}


def _valid_edge(edge: Any) -> tuple[str, str, str] | None:
    """(source, target, relation) of a persistable edge, else None.

    Valid = dict with non-empty endpoints/relation, no self-loop, valid names, no secrets.
    Single source of truth for both the edge-requirement check and edge persistence.
    """
    if not isinstance(edge, dict):
        return None
    source, target, relation = (str(edge.get(k, "")).strip() for k in ("source", "target", "relation"))
    if not (source and target and relation) or source == target:
        return None
    if not (is_valid_entity_name(source) and is_valid_entity_name(target)):
        return None
    if is_secret_token(source) or is_secret_token(target):
        return None
    return source, target, relation



def _flat(text: str) -> str:
    """Casefolded text with hyphens/underscores/whitespace runs collapsed to single spaces."""
    return " ".join(re.sub(r"[-_]+", " ", str(text or "").casefold()).split())


def _mentions(name: str, query: str) -> bool:
    """True when the user's own text names `name` (as a phrase, or via all its significant tokens)."""
    folded = _flat(name)
    if not folded:
        return False
    if folded in _flat(query):
        return True
    tokens = _significant_tokens(folded)
    return bool(tokens) and tokens <= _significant_tokens(_flat(query))


def _stem_overlap(name: str, query: str) -> bool:
    """Loose 5-letter word-stem overlap ("no-apologies" ~ "stop apologizing"); user text only."""
    parts = {p[:5] for p in re.findall(r"[a-z0-9]+", str(name or "").casefold()) if len(p) >= 5}
    words = {w[:5] for w in re.findall(r"[a-z0-9]+", (query or "").casefold()) if len(w) >= 5}
    return bool(parts & words)


def _user_states(name: str, query: str) -> bool:
    return _mentions(name, query) or _stem_overlap(name, query)


def corroborate_user_claims(extraction: Extraction, query: str) -> Extraction:
    """PRIV-003: demote Model B `user_explicit` claims the user's own message never states.

    The edge shape `User -[owns|prefers|demands]-> X` is not proof of a user assertion (the
    extractor also reads assistant text). A shape-promoted edge or declared target entity stays
    `user_explicit` only when its target is named in `query`; otherwise the provenance fields are
    removed so the engine keeps it `model_inferred` at <= MODEL_CONFIDENCE. The declared operator
    `person` and its `operates_host` edge are untouched.
    """

    def demote(item: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in item.items() if k not in ("origin", "confidence")}

    edges = []
    demoted_targets: set[str] = set()
    for edge in extraction.get("edges") or []:
        if (
            isinstance(edge, dict)
            and edge.get("origin") == USER_ORIGIN
            and str(edge.get("relation", "")) != "operates_host"
            and not _user_states(str(edge.get("target", "")), query)
        ):
            demoted_targets.add(str(edge.get("target", "")))
            edge = demote(edge)
        edges.append(edge)
    kept_targets = {
        str(e.get("target", "")) for e in edges if isinstance(e, dict) and e.get("origin") == USER_ORIGIN
    }
    entities = []
    for entity in extraction.get("entities") or []:
        name = str(entity.get("name", "")) if isinstance(entity, dict) else ""
        if isinstance(entity, dict) and name in demoted_targets - kept_targets and entity.get("archetype") != "person":
            entity = demote(entity)
        entities.append(entity)
    return {**extraction, "entities": entities, "edges": edges}


_CORRECTION_RE = re.compile(
    r"\b(?:no longer|not anymore|anymore|stopped|stop|sold|quit|dropped|gave up|got rid|switched|"
    r"switch to|replaced|ended|retired|from now on|going forward|never|instead|wrong|incorrect|"
    r"isn['’]t|aren['’]t|don['’]t|do not|doesn['’]t|not)\b",
    re.IGNORECASE,
)


def is_user_correction(query: str, source: str, target: str) -> bool:
    """PRIV-004: the user's own turn states a negation/correction and names the edge target."""
    if not _CORRECTION_RE.search(query or ""):
        return False
    return _user_states(target, query)
