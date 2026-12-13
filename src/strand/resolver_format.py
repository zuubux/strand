"""Rendering of a session delta into the `## Strand Memory` prompt block."""

from collections.abc import Callable, Iterable

from strand.common import BEDROCK_INVARIANT, PERSONALITY_ARCHETYPES
from strand.resolver_contradiction import Discrepancy
from strand.resolver_index import Edge, Entity, _clean
from strand.session import BEDROCK_ID, PERSONA_ANCHOR_ID, SessionDelta

_HEADER = "## Strand Memory"
ESTABLISHED_CONFIDENCE = 0.8  # facts at or above this are presented as established
# Personality sections in presentation order, hierarchically above working memory.
_PERSONALITY_SECTIONS = (
    ("trait", "[Persona Stance]"),
    ("directive", "[Operational Directives]"),
    ("preference", "[Interaction Preferences]"),
)
_WORKING_MEMORY = "[Working Memory]"
_CONTINUITY = "[Recent Continuity]"
_REALITY_CHECK = "[Reality Check - Attribute Discrepancy]"


def _marker(confidence: float) -> str:
    """Provisional-fact indicator for the downstream LLM; empty for established facts."""
    if confidence >= ESTABLISHED_CONFIDENCE:
        return ""
    return f" [inferred, confidence: {confidence:.2f}]"


def format_context_delta(
    entities: Iterable[Entity],
    edges: Iterable[Edge],
    delta: SessionDelta,
    persona_prompt: str = "",
    discrepancies: Iterable[Discrepancy] = (),
    continuity: Iterable[tuple[str, str]] = (),
    host_time: Callable[[], str] | None = None,
) -> str:
    """Render a session delta.

    Personality nodes (trait/directive/preference) are grouped under `[Persona Stance]`,
    `[Operational Directives]` and `[Interaction Preferences]`, above the factual graph. When
    any personality section is present the factual part is labelled `[Working Memory]`; with
    none, the output is the plain `Entities:`/`Relations:` block. Empty sections are omitted.
    `host_time` supplies the Turn 1 wall-clock line; it is injected by `resolver.py`, which owns
    the (test-frozen) clock.
    """
    entities = list(entities)
    names = {e.id: _clean(e.name) for e in entities}
    new_entities = set(delta.entity_ids)
    new_edges = set(delta.edge_ids)
    personality_ids = {e.id for e in entities if e.archetype in PERSONALITY_ARCHETYPES}

    def describe(entity: Entity, with_archetype: bool) -> str:
        line = f"- {names[entity.id]}"
        if with_archetype:
            line += f" ({_clean(entity.archetype)})"
        summary = _clean(entity.summary)
        line = f"{line}: {summary}" if summary else line
        return line + _marker(entity.confidence)

    entity_lines = [
        describe(e, True) for e in entities if e.id in new_entities and e.id not in personality_ids
    ]
    edge_lines = [
        f"- {names[edge.source_id]} -{_clean(edge.relation)}-> {names[edge.target_id]}"
        f"{_marker(edge.confidence)}"
        for edge in edges
        if edge.id in new_edges
        and edge.source_id not in personality_ids
        and edge.target_id not in personality_ids
    ]

    sections: list[str] = []
    anchor = _clean(persona_prompt) if PERSONA_ANCHOR_ID in new_entities else ""
    for archetype, title in _PERSONALITY_SECTIONS:
        body = [describe(e, False) for e in entities if e.id in new_entities and e.archetype == archetype]
        if archetype == "trait" and anchor:
            body.insert(0, anchor)
        if body:
            sections += [title, *body]

    lines = [_HEADER]
    if BEDROCK_ID in new_entities:
        lines.append(BEDROCK_INVARIANT)
    alerts = list(discrepancies)
    if alerts:
        lines.append(_REALITY_CHECK)
        for d in alerts:
            lines += [
                f"- Discrepancy on {d.entity}:",
                f"  * Stored fact: [{d.relation}] -> {d.target}",
                f"  * Query phrasing: mentions '{d.token}'",
            ]
        lines.append("- Clarify or challenge this discrepancy rather than assuming the contradictory spec.")
    lines += sections
    recent = [f"- {day}: {text}" for day, text in continuity]
    if recent:
        lines += [_CONTINUITY, *recent]
    if (sections or recent) and (entity_lines or edge_lines):
        lines.append(_WORKING_MEMORY)
    if entity_lines:
        lines += ["Entities:", *entity_lines]
    if edge_lines:
        lines += ["Relations:", *edge_lines]
    if host_time is not None and BEDROCK_ID in new_entities:  # Turn 1 only (0-token tax after)
        lines.append(host_time())
    return "\n".join(lines)
