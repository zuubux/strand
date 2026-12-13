"""Heuristic (pattern-based) extraction and the substantive-exchange gate."""

import json
import re
from typing import Any

from .common import MAX_SUMMARY_LEN, MODEL_CONFIDENCE
from .grounding import (
    MODEL_ORIGIN,
    USER_CONFIDENCE,
    USER_ORIGIN,
    Extraction,
    _clamp_model_item,
    ground_extraction,
)
from .stopwords import is_stop_word, is_valid_entity_name

# PERF-001: a bounded word run (<= 8 words) keeps the edge/is/name scans linear on long capitalised runs.
_NAME = r"[A-Z][\w\-]{0,63}(?:\s+[A-Z][\w\-]{0,63}){0,7}"
_RELATIONS = (
    "works at|works on|works for|reports to|manages|leads|owns|uses|maintains|"
    "drives|lives in|depends on|is part of|belongs to"
)
_EDGE_RE = re.compile(rf"\b({_NAME})\s+({_RELATIONS})\s+({_NAME})")
_IS_RE = re.compile(rf"\b({_NAME})\s+is\s+((?:a|an|the)\s+[^.!?\n]+)")
_NAME_RE = re.compile(rf"\b{_NAME}")
_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")
_HEADING_LINE_RE = re.compile(r"^[ \t]{0,3}#{1,6}(?:[ \t].*)?$", re.MULTILINE)
_BOLD_LABEL_RE = re.compile(r"\*\*[^*\n]+:\*\*|\*\*[^*\n]+\*\*:")

# Phrases where the user says a relationship has ended (heuristic fallback only).
_SEVER_RE = re.compile(
    rf"\b(?:I|we)\s+(?:sold|no longer (?:use|own|drive|work (?:at|for|on)|maintain|manage|lead)|"
    rf"stopped\s+(?:using|driving|working (?:at|for|on)|maintaining))\s+(?:my\s+|the\s+|our\s+)?(?P<target>{_NAME})"
)
_SEVER_RELATIONS = {
    "sold": "owns", "use": "uses", "own": "owns", "drive": "drives", "maintain": "maintains",
    "manage": "manages", "lead": "leads", "using": "uses", "driving": "drives", "maintaining": "maintains",
}

# Explicit user commands to erase an entity (heuristic fallback only). "don't forget X" is a
# remember-request and never matches; "delete" needs an explicit entity/note/record qualifier.
_FORGET_RE = re.compile(
    rf"(?<![Dd]on't )(?<![Dd]ont )(?<![Dd]o not )(?<![Dd]on’t )\b(?:(?i:forget(?:\s+about)?|erase|scrub)|(?i:delete)(?=\s+(?i:(?:the|my)\s+)?(?i:entity|note|record|memory)\b))"
    rf"\s+(?i:(?:the|my)\s+)?(?:(?i:entity|note|record|memory)\s+(?i:(?:for|about|on|of)\s+)?)?(?P<name>{_NAME})"
)

_MIN_QUERY_WORDS = 4
_TRIVIAL_WORDS = frozenset(
    "hi hello hey yo hiya thanks thank thx ty cheers you ok okay k kk sure yes yep yeah no nope "
    "sounds good great cool nice fine alright right got it bye goodbye see later cya morning "
    "evening afternoon night there all please very much so lol".split()
)
_FACT_RES = (
    re.compile(r"\b(remember|note|keep in mind|don'?t forget|fyi)\b", re.IGNORECASE),
    re.compile(r"\bmy\s+\w+(?:\s+\w+)?\s+(?:is|are|was|were)\b", re.IGNORECASE),
    re.compile(r"\b\w+\s+(?:is|are)\s+\w+", re.IGNORECASE),
    re.compile(rf"\b{_NAME}\s+(?:{_RELATIONS})\b"),
)
_MY_FACT_RE = re.compile(
    r"\bmy\s+(?P<attr>[\w\- ]+?)\s+(?:is|are)\s+(?:a|an)\s+(?P<value>[^.!?,\n]+?)"
    r"(?:\s+with\s+(?:a|an)\s+(?P<part>[^.!?,\n]+?))?\s*(?=[.!?,\n]|$)",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r"^(?:19|20)\d{2}\s+")
_VEHICLE_ATTR_RE = re.compile(r"\b(car|truck|bike|motorcycle|vehicle|van|suv)\b", re.IGNORECASE)
_ENGINE_RE = re.compile(r"\b(engine|motor|turbo|v\d{1,2}|[ilf]\d|flat[- ]?\d)\b|^[A-Z]\d{2}\b", re.IGNORECASE)
_IS_A_RE = re.compile(r"\b(?:is|are)\s+an?\s+\w", re.IGNORECASE)
_WITH_A_RE = re.compile(r"\bwith\s+an?\s+\w", re.IGNORECASE)
_ASSERTION_RES = (_FACT_RES[0], _FACT_RES[1], _EDGE_RE, _IS_RE, _IS_A_RE, _WITH_A_RE)
_BOILERPLATE_RESPONSES = frozenset(
    {
        "ok", "okay", "sure", "got it", "noted", "understood", "done", "yes", "no",
        "hi", "hello", "hi there", "hello there", "hey", "bye", "goodbye",
        "thanks", "thank you", "youre welcome", "you are welcome", "no problem",
        "sounds good", "great", "you got it", "my pleasure",
        "how can i help", "how can i help you", "how can i help you today",
        "hello how can i help you", "hello how can i help you today",
        "hi how can i help you", "hi how can i help you today",
        "hi there how can i help you today", "hello there how can i help you today",
        "how can i assist you", "how can i assist you today",
        "is there anything else i can help with", "anything else",
    }
)


def _words(text: str) -> list[str]:
    return re.sub(r"[^\w\s]", " ", (text or "").lower().replace("'", "")).split()


def is_substantive_exchange(query: str, response: str) -> bool:
    """Gate distillation: True only when the exchange carries real signal.

    Rejects empty input, short queries made solely of greetings/pleasantries/acknowledgments
    (unless they contain an explicit fact assertion) and empty or boilerplate responses.
    """
    if not (query or "").strip() or not (response or "").strip():
        return False
    words = _words(query)
    if not words:
        return False
    if len(words) < _MIN_QUERY_WORDS and all(w in _TRIVIAL_WORDS for w in words):
        if not any(p.search(query) for p in _FACT_RES):
            return False
    reply = _words(response)
    if not reply or " ".join(reply) in _BOILERPLATE_RESPONSES:
        return False
    return True


def _clean_name(raw: str) -> str:
    words = raw.split()
    while words and is_stop_word(words[0]):
        words.pop(0)
    return " ".join(words)


def strip_markdown_structure(text: str) -> str:
    """Remove Markdown heading lines and bold section labels (`**Label:**`) from assistant text.

    Headings are formatting, not facts: their words must never become graph entities.
    """
    return _BOLD_LABEL_RE.sub(" ", _HEADING_LINE_RE.sub("", text or ""))


def _first_sentence(text: str, limit: int = 160) -> str:
    text = " ".join(text.split())
    sentence = _SENTENCE_RE.split(text, maxsplit=1)[0] if text else ""
    return sentence[:limit]


def _narrative(query: str, response: str) -> str:
    asked = _first_sentence(query)
    answered = _first_sentence(response)
    parts = []
    if asked:
        parts.append(f"User asked: {asked}")
    if answered:
        parts.append(f"Assistant replied: {answered}")
    return " ".join(parts)


def _is_user_assertion(sentence: str) -> bool:
    """True for sentences where the user states a fact ("remember ...", "my X is ...", "A manages B")."""
    if sentence.rstrip().endswith("?"):
        return False
    return any(p.search(sentence) for p in _ASSERTION_RES)


def _split_user_assertions(query: str) -> tuple[str, str]:
    """Split a user query into (asserted-fact sentences, everything else)."""
    asserted, other = [], []
    for sentence in _SENTENCE_RE.split(query or ""):
        (asserted if _is_user_assertion(sentence) else other).append(sentence)
    return " ".join(asserted), " ".join(other)


def _pattern_extract(
    text: str,
    origin: str,
    confidence: float,
    entities: dict[str, dict[str, Any]],
    edges: list[dict[str, Any]],
) -> None:
    """Pattern-extract `text` into the shared accumulators, tagging new items with provenance."""
    tag = {"origin": origin, "confidence": confidence}
    local: set[str] = set()

    def add(name: str) -> None:
        local.add(name)
        entities.setdefault(name, {"name": name, **tag})

    for m in list(_MY_FACT_RE.finditer(text)):
        value = _YEAR_RE.sub("", m.group("value").strip())
        name = _clean_name(value)
        if not name or not (name[0].isupper() or name[0].isdigit()) or not is_valid_entity_name(name):
            continue
        attr = m.group("attr").strip()
        part = m.group("part")
        archetype = "vehicle" if _VEHICLE_ATTR_RE.search(attr) else "project" if "project" in attr.lower() else "concept"
        add(name)
        entities[name].setdefault("archetype", archetype)
        entities[name].setdefault("summary", f"My {attr}: {m.group('value').strip()}"[:MAX_SUMMARY_LEN])
        part_name = _clean_name(part.strip()) if part else ""
        if part_name and part_name != name and is_valid_entity_name(part_name):
            add(part_name)
            entities[part_name].setdefault("archetype", "system")
            relation = "has_engine" if _ENGINE_RE.search(part_name) else "has_component"
            edges.append({"source": name, "target": part_name, "relation": relation, "weight": 1.0, **tag})
    # Consumed spans must not be re-scanned by the generic capitalised-phrase pass (no orphans).
    text = _MY_FACT_RE.sub(" ", text)

    for raw in _NAME_RE.findall(text):
        name = _clean_name(raw)
        if is_valid_entity_name(name):
            add(name)

    for m in _IS_RE.finditer(text):
        name = _clean_name(m.group(1))
        # Never let a lower-confidence pass retag or re-summarize an already-asserted entity.
        if name in local and entities[name]["confidence"] <= confidence:
            entities[name]["summary"] = m.group(2).strip()[:MAX_SUMMARY_LEN]
            entities[name].update(tag)

    for m in _EDGE_RE.finditer(text):
        source, target = _clean_name(m.group(1)), _clean_name(m.group(3))
        if source != target and is_valid_entity_name(source) and is_valid_entity_name(target):
            add(source)
            add(target)
            edges.append(
                {"source": source, "target": target, "relation": m.group(2).lower().replace(" ", "_"), **tag}
            )


def _severed_edges(query: str) -> list[dict[str, Any]]:
    """Basic negation detection: "I sold Atlas" / "I no longer use Postgres" -> deprecated edges from `User`."""
    found = []
    for m in _SEVER_RE.finditer(query or ""):
        verb = m.group(0).split()[1].lower()
        verb = m.group(0).split()[3].lower() if verb == "no" else verb
        verb = m.group(0).split()[2].lower() if verb == "stopped" else verb
        relation = _SEVER_RELATIONS.get(verb)
        target = _clean_name(m.group("target"))
        if relation and target and is_valid_entity_name(target):
            found.append({"source": "User", "target": target, "relation": relation, "reason": m.group(0)[:MAX_SUMMARY_LEN]})
    return found


def _forget_commands(query: str) -> tuple[list[str], str]:
    """(entity names the user ordered forgotten, query with those commands removed)."""
    names: list[str] = []
    for m in _FORGET_RE.finditer(query or ""):
        name = _clean_name(m.group("name"))
        if name and name not in names and is_valid_entity_name(name):
            names.append(name)
    return names, _FORGET_RE.sub(" ", query or "")


_FORGET_VERB_RE = re.compile(
    r"(?<![Dd]on't )(?<![Dd]ont )(?<![Dd]o not )(?<![Dd]on’t )\b(?:forget|erase|scrub|delete)\b", re.IGNORECASE
)


def _corroborated_forgets(query: str, names: Any) -> list[str]:
    """Subset of `names` the user's own prompt backs: a forget command plus a mention of the name."""
    if not isinstance(names, list) or not _FORGET_VERB_RE.search(query or ""):
        return []
    folded = (query or "").casefold()
    return [
        n
        for n in names
        if isinstance(n, str)
        and n.strip()
        and re.search(rf"(?<!\w){re.escape(n.strip().casefold())}(?!\w)", folded)
    ]



def heuristic_extract(query: str, response: str) -> Extraction:
    """Lightweight fallback extractor.

    Prefers a structured JSON block in the response (```json {...}```); otherwise uses
    patterns: capitalised phrases become entities, "X is a/the ..." becomes a summary and
    "X <relation> Y" (e.g. "Marcus manages Atlas") becomes an edge.
    """
    for match in _JSON_BLOCK_RE.finditer(response):
        try:
            data = json.loads(match.group(1))
        except ValueError:
            continue
        if isinstance(data, dict) and ("entities" in data or "edges" in data):
            data.setdefault("summary", _narrative(query, response))
            # Assistant output is untrusted: clamp provenance and never accept its
            # destructive directives; only the user's own prompt can forget or sever.
            for key in ("entities", "edges"):
                items = data.get(key)
                data[key] = [_clamp_model_item(i) for i in items if isinstance(i, dict)] if isinstance(items, list) else []
            data["forgotten_entities"] = _forget_commands(query)[0]
            data["deprecated_edges"] = _severed_edges(query)
            return ground_extraction(data, query)

    forgotten, scan_query = _forget_commands(query)
    user_text, other_text = _split_user_assertions(scan_query)
    entities: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    # User assertions first so their provenance wins when the assistant repeats a fact.
    _pattern_extract(user_text, USER_ORIGIN, USER_CONFIDENCE, entities, edges)
    _pattern_extract(f"{other_text}\n{strip_markdown_structure(response)}", MODEL_ORIGIN, MODEL_CONFIDENCE, entities, edges)
    extraction = {"entities": list(entities.values()), "edges": edges, "summary": _narrative(query, response)}
    extraction = ground_extraction(extraction, query)
    extraction["deprecated_edges"] = _severed_edges(query)
    extraction["forgotten_entities"] = forgotten
    return extraction
