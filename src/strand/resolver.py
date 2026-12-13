"""Context resolver: maps a prompt onto the entity graph and emits a compact, session-aware delta.

Pure helpers live in `resolver_index`, `resolver_contradiction` and `resolver_format`. The clock
(`datetime`, `_parse_time`, `effective_priority`, `_host_temporal_context`) stays here so the
test fixture that freezes `strand.resolver.datetime` covers every time-sensitive path.
"""

import asyncio
import math
import re
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any

from strand.common import (
    DEFAULT_CONTINUITY_HORIZON_DAYS,
    DEFAULT_CONTINUITY_MAX_EPISODES,
    DECAY_PRIORITY_FLOOR,
    DERIVED_PERMANENT_HALF_LIFE_DAYS,
    MIN_EDGE_CONFIDENCE,
    PERSONALITY_ARCHETYPES,
    is_derived_personality,
    is_private,
    load_metadata,
)
from strand.db import PRIVATE_ENTITY_SQL, DatabaseManager
from strand.embed import Embedder, EmbeddingUnavailable
from strand.logging import get_logger
# Re-exported names (moved helpers other modules and tests import from here).
from strand.resolver_contradiction import (  # noqa: F401
    _ATTRIBUTE_KEYWORDS,
    Discrepancy,
    _spec_classes,
    detect_discrepancies,
)
from strand.resolver_format import (  # noqa: F401
    _PERSONALITY_SECTIONS,
    ESTABLISHED_CONFIDENCE,
    _marker,
)
from strand.resolver_format import format_context_delta as _render_context_delta
from strand.resolver_index import (  # noqa: F401
    MIN_TOKEN_LENGTH,
    MODEL_TOKEN_LENGTH,
    Edge,
    Entity,
    _build_snapshot,
    _clean,
    _entity_from_row,
    _first_match,
    _fold,
    _Indexed,
    _index_row,
    _is_usable_token,
    _is_word_char,
    _lexical_hits,
    _Snapshot,
)
from strand.session import BEDROCK_ID, PERSONA_ANCHOR_ID, SessionDelta, SessionLedger

__all__ = [
    "BEDROCK_ID",
    "ContextResolver",
    "Discrepancy",
    "Edge",
    "Entity",
    "detect_discrepancies",
    "effective_priority",
    "format_context_delta",
]

MAX_HOPS_LIMIT = 2
MIN_EFFECTIVE_PRIORITY = DECAY_PRIORITY_FLOOR  # with decay enabled, candidates below this are pruned
MAX_FREQUENCY_FACTOR = 1.5  # cap on the access-frequency boost
FREQUENCY_STEP = 0.05  # boost per recorded access
MAX_PERSONALITY_ENTITIES = 20  # cap on always-on personality nodes recalled per turn
CONTINUITY_OVERFETCH = 20  # spare candidates so seen/private episodes cannot starve the result
MAX_CONTINUITY_CHARS = 240  # cap on one episode narrative rendered into the prompt
logger = get_logger("resolver")


def _parse_time(value: str | datetime | None) -> datetime | None:
    """SQLite CURRENT_TIMESTAMP (naive UTC) or ISO text -> aware UTC datetime; None if unusable."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def effective_priority(
    confidence: float,
    weight: float,
    access_count: int = 0,
    last_accessed_at: str | datetime | None = None,
    created_at: str | datetime | None = None,
    *,
    now: datetime,
    decay_enabled: bool = False,
    half_life_days: float = 30.0,
    derived_permanent: bool = False,
) -> float:
    """Retrieval priority of a fact.

    Without decay: `confidence * weight`. With decay, additionally multiplied by
    `2 ** (-max(0, days_since_reference) / half_life_days)` (reference = last access, else
    creation) and `min(1.5, 1 + 0.05 * access_count)`. A fact with no usable timestamp is
    treated as fresh. `derived_permanent` (a `model_inferred` personality node) keeps decaying
    under Permanent (`decay_enabled=False`) on the `DERIVED_PERMANENT_HALF_LIFE_DAYS` half-life.
    """
    base = confidence * weight
    if derived_permanent and not decay_enabled:
        decay_enabled, half_life_days = True, DERIVED_PERMANENT_HALF_LIFE_DAYS
    try:
        half_life_ok = math.isfinite(half_life_days) and half_life_days > 0
    except TypeError:
        half_life_ok = False
    if not decay_enabled or not half_life_ok:
        return base
    ref = _parse_time(last_accessed_at) or _parse_time(created_at)
    delta_days = (now - ref).total_seconds() / 86400.0 if ref is not None else 0.0
    decay_factor = 2.0 ** (-max(0.0, delta_days) / half_life_days)
    frequency_factor = min(MAX_FREQUENCY_FACTOR, 1.0 + FREQUENCY_STEP * (access_count or 0))
    return base * decay_factor * frequency_factor



_ARCHETYPE_WORDS = frozenset({"car", "cars", "vehicle", "vehicles"})
_SELF_HISTORY_WORDS = frozenset({"my", "mine", "history", "past", "owned", "own", "previous", "previously"})
_OWNERSHIP_RELATIONS = ("owns", "owned", "previously_owned")


def _is_collection_query(haystack: str) -> bool:
    """True when a casefolded query asks for the operator's vehicles as a collection."""
    words = set(re.findall(r"[\w']+", haystack))
    return bool(words & _ARCHETYPE_WORDS) and bool(words & _SELF_HISTORY_WORDS)


def _is_active_edge(row: dict) -> bool:
    """Deprecated/severed edges (weight <= 0, confidence < 0.2, metadata.deprecated) are never recalled."""
    if row["weight"] <= 0.0 or row["confidence"] < MIN_EDGE_CONFIDENCE:
        return False
    meta = row.get("metadata")
    return not (isinstance(meta, dict) and meta.get("deprecated") is True)



def _host_temporal_context() -> str:
    """Host wall-clock line so the model does not fall back to its training-cutoff year."""
    now = datetime.now().astimezone()
    return f"[Host Temporal Context: {now.strftime('%A, %B %d, %Y %H:%M:%S %Z')}]"


def format_context_delta(
    entities: Iterable[Entity],
    edges: Iterable[Edge],
    delta: SessionDelta,
    persona_prompt: str = "",
    discrepancies: Iterable[Discrepancy] = (),
    continuity: Iterable[tuple[str, str]] = (),
) -> str:
    """Render a session delta (see `resolver_format`), stamping the host clock on Turn 1."""
    return _render_context_delta(
        entities, edges, delta, persona_prompt, discrepancies, continuity, _host_temporal_context
    )


_format_delta = format_context_delta


class ContextResolver:
    """Resolves a prompt to the graph neighbourhood the LLM has not seen yet this session."""

    def __init__(
        self,
        db: DatabaseManager,
        ledger: SessionLedger | None = None,
        *,
        max_hops: int = MAX_HOPS_LIMIT,
        edge_limit: int = 10,
        max_entities: int = 5,
        embedder: Embedder | None = None,
        distance_threshold: float = 1.0,
        decay_enabled: bool = False,
        decay_half_life_days: float = 30.0,
        clock: Callable[[], datetime] | None = None,
        persona_prompt: str = "",
        continuity_horizon_days: float = DEFAULT_CONTINUITY_HORIZON_DAYS,
        continuity_max_episodes: int = DEFAULT_CONTINUITY_MAX_EPISODES,
    ) -> None:
        if not 1 <= max_hops <= MAX_HOPS_LIMIT:
            raise ValueError(f"max_hops must be between 1 and {MAX_HOPS_LIMIT}, got {max_hops}")
        if edge_limit < 1 or max_entities < 1:
            raise ValueError("edge_limit and max_entities must be at least 1")
        if decay_half_life_days <= 0:
            raise ValueError(f"decay_half_life_days must be positive, got {decay_half_life_days}")
        self.db = db
        self.persona_prompt = persona_prompt.strip() if isinstance(persona_prompt, str) else ""
        self.continuity_horizon_days = float(continuity_horizon_days)
        self.continuity_max_episodes = int(continuity_max_episodes)
        self.decay_enabled = decay_enabled
        self.decay_half_life_days = float(decay_half_life_days)
        self._clock = clock if clock is not None else (lambda: datetime.now(UTC))
        self.ledger = ledger if ledger is not None else SessionLedger()
        self.max_hops = max_hops
        self.edge_limit = edge_limit
        self.max_entities = max_entities
        self.embedder = embedder
        self.distance_threshold = distance_threshold
        self._snapshot: _Snapshot | None = None
        self.cache_loads = 0  # full entity-table loads (cache misses)
        self.cache_hits = 0

    async def _cache_key(self) -> tuple[int, int]:
        """(in-process write_version, SQLite data_version).

        `PRAGMA data_version` changes when *another* connection commits (e.g. `strand mark-private`
        run from the CLI), so out-of-process privacy changes also invalidate the cache.
        """
        async with self.db.conn.execute("PRAGMA data_version") as cur:
            row = await cur.fetchone()
        return self.db.write_version, int(row[0])

    async def _query_private_ids(self) -> frozenset[int]:
        async with self.db.conn.execute(
            f"SELECT en.id FROM entities AS en WHERE {PRIVATE_ENTITY_SQL.format(t='en')}"
        ) as cur:
            return frozenset(r[0] for r in await cur.fetchall())

    async def _entity_snapshot(self) -> _Snapshot:
        """Entity/alias index, reused until the database write version moves.

        With decay enabled the access columns drive ranking and change on every recall, so the
        index is rebuilt per request instead of cached.
        """
        key = None if self.decay_enabled else await self._cache_key()
        snap = self._snapshot
        if key is not None and snap is not None and snap.key == key:
            self.cache_hits += 1
            return snap
        async with self.db.conn.execute(
            "SELECT id, name, archetype, summary, metadata, origin, confidence, "
            "access_count, last_accessed_at, created_at FROM entities ORDER BY id"
        ) as cur:
            rows = await cur.fetchall()
        private = await self._query_private_ids()
        snap = await asyncio.to_thread(_build_snapshot, key, rows, private)
        self.cache_loads += 1
        if key is not None:
            self._snapshot = snap
        return snap

    def _priority(self, item: Entity | Edge, now: datetime) -> float:
        weight = getattr(item, "weight", 1.0)
        return effective_priority(
            item.confidence,
            weight,
            item.access_count,
            item.last_accessed_at,
            item.created_at,
            now=now,
            decay_enabled=self.decay_enabled,
            half_life_days=self.decay_half_life_days,
            derived_permanent=isinstance(item, Entity) and is_derived_personality(item.archetype, item.origin),
        )

    async def match_entities(
        self, query: str, allow_private: bool = False, limit: int | None = None
    ) -> list[Entity]:
        """Entities whose name or metadata alias appears in `query` (case-insensitive, whole word).

        Results are ordered by first mention in the query and capped at `max_entities`. An
        archetype-level collection query ("car"/"vehicles" plus "my"/"history"/"past"/"owned")
        also leads with the operator's active owned and previously owned `vehicle` entities.
        """
        cap = self.max_entities if limit is None else limit
        haystack = _fold(query)
        if not haystack:
            return []
        snap = await self._entity_snapshot()
        entries = snap.entries if allow_private else snap.public
        rows = [e.row for e in entries]

        collection = await self._operator_vehicles(haystack, rows) if _is_collection_query(haystack) else []
        hits, token_hits, phrase_ids = await asyncio.to_thread(_lexical_hits, haystack, entries)
        # Rank: strong hits first (OBS-RES-001: exact multi-word phrase or 2+ overlapping tokens, so a 0.60
        # model_inferred "Keychron K2 Pro" is not crowded out by single-token noise under the cap), then higher confidence (user
        # facts beat model-inferred noise), then exact before token matches, first mention, id.
        ranked = [(0, *h) for h in hits] + [(1, *h) for h in token_hits]
        tier = lambda r: 0 if r[3].id in phrase_ids else 1  # noqa: E731
        if self.decay_enabled:
            now = self._clock()
            prio = {r[3].id: self._priority(r[3], now) for r in ranked}
            ranked = [r for r in ranked if prio[r[3].id] >= MIN_EFFECTIVE_PRIORITY]
            ranked.sort(key=lambda r: (tier(r), -prio[r[3].id], r[0], r[1], r[2]))
        else:
            ranked.sort(key=lambda r: (tier(r), -r[3].confidence, r[0], r[1], r[2]))
        matched = [entity for *_, entity in ranked]
        collected = {e.id for e in collection}
        matched = (collection + [e for e in matched if e.id not in collected])[:cap]
        if self.embedder is not None and self.db.vec_enabled and len(matched) < cap:
            matched += await self._semantic_hits(query, rows, {e.id for e in matched}, cap)
        return matched[:cap]

    async def _operator_vehicles(self, haystack: str, rows: Iterable) -> list[Entity]:
        """Tier 0: active `vehicle` entities the operator owns or previously owned (archetype query).

        `rows` is already privacy-filtered. The operator is the generic `User` or any `person` with an
        `operates_host` edge; severed edges (see `_is_active_edge`) are skipped.
        """
        marks = ",".join("?" for _ in _OWNERSHIP_RELATIONS)
        async with self.db.conn.execute(
            "SELECT ed.weight, ed.confidence, ed.metadata, ed.target_id FROM edges AS ed "
            "JOIN entities AS s ON s.id = ed.source_id JOIN entities AS t ON t.id = ed.target_id "
            f"WHERE t.archetype = 'vehicle' AND s.archetype = 'person' AND ed.relation IN ({marks}) "
            "AND (lower(s.name) = 'user' OR EXISTS (SELECT 1 FROM edges AS h WHERE h.source_id = s.id "
            "AND h.relation = 'operates_host')) ORDER BY ed.id",
            _OWNERSHIP_RELATIONS,
        ) as cur:
            edge_rows = await cur.fetchall()
        by_id = {r["id"]: r for r in rows}
        found: dict[int, Entity] = {}
        for weight, confidence, raw, target_id in edge_rows:
            active = {"weight": weight, "confidence": confidence, "metadata": load_metadata(raw)}
            if target_id in by_id and target_id not in found and _is_active_edge(active):
                found[target_id] = _entity_from_row(by_id[target_id])
        return list(found.values())

    async def _semantic_hits(
        self, query: str, rows: Iterable, taken: set[int], cap: int | None = None
    ) -> list[Entity]:
        """Tier 3: vector KNN over entity embeddings, nearest first, excluding `taken`.

        `rows` is already privacy-filtered, so private entities never surface here
        unless the caller allowed them.
        """
        try:
            vector = await asyncio.to_thread(self.embedder.embed, query)
        except EmbeddingUnavailable:
            return []  # lexical-only fallback; the embedder already logged the warning
        cap = self.max_entities if cap is None else cap
        ids = await self.db.find_similar_entities(
            vector, limit=cap * 4 + len(taken), distance_threshold=self.distance_threshold
        )
        by_id = {r["id"]: r for r in rows}
        hits: list[Entity] = []
        for entity_id in ids:
            row = by_id.get(entity_id)
            if row is None or entity_id in taken:
                continue
            entity = _entity_from_row(row)
            if self.decay_enabled and self._priority(entity, self._clock()) < MIN_EFFECTIVE_PRIORITY:
                continue
            hits.append(entity)
        return hits[: cap - len(taken)]

    async def _private_ids(self) -> set[int]:
        """Private entity ids: the cached set when fresh, else a direct `PRIVATE_ENTITY_SQL` query."""
        snap = self._snapshot
        if snap is not None and not self.decay_enabled and snap.key == await self._cache_key():
            return set(snap.private_ids)
        return set(await self._query_private_ids())

    @staticmethod
    def _edge_from_row(row) -> Edge:
        return Edge(
            row["edge_id"],
            row["source_id"],
            row["target_id"],
            row["relation"],
            row["origin"],
            row["confidence"],
            row["weight"],
            row["edge_access_count"],
            row["edge_last_accessed_at"],
            row["edge_updated_at"],
        )

    async def gather(self, query: str, allow_private: bool = False) -> tuple[list[Entity], list[Edge]]:
        """Matched entities plus their `max_hops` neighbourhood, de-duplicated across roots.

        Unless `allow_private`, private entities and every edge touching them are omitted.
        """
        entities, edges, _ = await self._gather_with_roots(query, allow_private)
        return entities, edges

    async def _gather_with_roots(
        self, query: str, allow_private: bool = False
    ) -> tuple[list[Entity], list[Edge], list[Entity]]:
        roots = await self.match_entities(query, allow_private)
        hidden = set() if allow_private else await self._private_ids()
        entities = {e.id: e for e in roots}
        edges: dict[int, Edge] = {}
        now = self._clock()
        for root in roots:
            rows = await self.db.get_entity_subgraph(
                root.id, max_hops=self.max_hops, limit=self.edge_limit, active_only=True
            )
            rows = [r for r in rows if _is_active_edge(r)]
            if self.decay_enabled:
                scored = [(self._priority(self._edge_from_row(r), now), r) for r in rows]
                scored = [(p, r) for p, r in scored if p >= MIN_EFFECTIVE_PRIORITY]
                scored.sort(key=lambda pr: (pr[1]["hop"], -pr[0], pr[1]["edge_id"]))
                rows = [r for _, r in scored]
            for row in rows:
                if row["source_id"] in hidden or row["target_id"] in hidden:
                    continue
                edges.setdefault(row["edge_id"], self._edge_from_row(row))
                for side in ("source", "target"):
                    entity_id = row[f"{side}_id"]
                    if entity_id not in entities:
                        entities[entity_id] = _entity_from_row(row, f"{side}_")
        return list(entities.values()), list(edges.values()), roots

    async def recent_continuity(
        self, roots: list[Entity], session_id: str, allow_private: bool = False
    ) -> tuple[list[int], list[tuple[str, str]]]:
        """Novel recent episodes for the matched `roots`: (episode ids, (date, narrative) pairs).

        Episodes already shown to `session_id` and, unless `allow_private`, episodes that touch
        any private entity are dropped. Fails open to "no continuity" on a database error.
        """
        if not roots or self.continuity_max_episodes < 1 or self.continuity_horizon_days <= 0:
            return [], []
        seen = self.ledger.seen_episode_ids(session_id)
        try:
            rows = await self.db.get_recent_episodes_for_entities(
                [e.id for e in roots],
                max_age_days=self.continuity_horizon_days,
                limit=self.continuity_max_episodes + len(seen) + CONTINUITY_OVERFETCH,
                exclude_session_id=session_id,
            )
            hidden = set() if allow_private else await self._private_ids()
        except Exception:
            logger.warning("episodic lookup failed; continuity skipped", exc_info=True)
            return [], []
        ids: list[int] = []
        lines: list[tuple[str, str]] = []
        for row in rows:
            if row["id"] in seen or hidden.intersection(i for i in row["entities"] if isinstance(i, int)):
                continue
            text = _clean(row["narrative"])
            if len(text) > MAX_CONTINUITY_CHARS:
                text = text[: MAX_CONTINUITY_CHARS - 3].rstrip() + "..."
            ids.append(row["id"])
            lines.append((str(row["created_at"])[:10], text))
            if len(ids) >= self.continuity_max_episodes:
                break
        return ids, lines

    async def personality_entities(self, allow_private: bool = False) -> list[Entity]:
        """Active trait/directive/preference nodes, recalled on every turn regardless of the query.

        A node is active when it has no edges (seeded directly) or at least one live edge;
        a node whose every edge was deprecated has been superseded and is omitted.
        """
        marks = ",".join("?" for _ in PERSONALITY_ARCHETYPES)
        async with self.db.conn.execute(
            "SELECT id, name, archetype, summary, metadata, origin, confidence, "
            "access_count, last_accessed_at, created_at FROM entities "
            f"WHERE archetype IN ({marks}) ORDER BY confidence DESC, id",
            tuple(sorted(PERSONALITY_ARCHETYPES)),
        ) as cur:
            rows = await cur.fetchall()
        if not allow_private:
            rows = [r for r in rows if not is_private(r["archetype"], r["metadata"])]
        if not rows:
            return []
        ids = [r["id"] for r in rows]
        marks = ",".join("?" for _ in ids)
        async with self.db.conn.execute(
            "SELECT source_id, target_id, weight, confidence, metadata FROM edges "
            f"WHERE source_id IN ({marks}) OR target_id IN ({marks})",
            (*ids, *ids),
        ) as cur:
            edge_rows = await cur.fetchall()
        has_edge: set[int] = set()
        live: set[int] = set()
        for e in edge_rows:
            active = _is_active_edge(
                {"weight": e["weight"], "confidence": e["confidence"], "metadata": load_metadata(e["metadata"])}
            )
            for end in (e["source_id"], e["target_id"]):
                has_edge.add(end)
                if active:
                    live.add(end)
        keep = [r for r in rows if r["id"] not in has_edge or r["id"] in live]
        entities = [_entity_from_row(r) for r in keep]
        # Unreinforced model_inferred traits fade (90-day half-life under Permanent); user_explicit stays.
        now = self._clock()
        entities = [
            e
            for e in entities
            if not is_derived_personality(e.archetype, e.origin)
            or self._priority(e, now) >= MIN_EFFECTIVE_PRIORITY
        ]
        return entities[:MAX_PERSONALITY_ENTITIES]

    async def resolve(
        self,
        query: str,
        session_id: str,
        allow_private: bool = False,
    ) -> str:
        """Markdown block of facts new to `session_id`, or "" if there is nothing to add.

        Facts are marked as seen as soon as they are returned, so callers should
        inject the result into the prompt (or `ledger.reset` the session on failure).
        """
        entities, edges, roots = await self._gather_with_roots(query, allow_private)
        discrepancies = detect_discrepancies(entities, edges, query)
        known = {e.id for e in entities}
        entities += [e for e in await self.personality_entities(allow_private) if e.id not in known]
        if entities:
            try:
                await self.db.touch_access([e.id for e in entities], [e.id for e in edges])
            except Exception:
                logger.warning("touch_access failed; recall continues", exc_info=True)
        # Bedrock is unconditional on Turn 1 (C3); persona_prompt stays as the baseline anchor
        # alongside learned stance nodes (C1).
        persona_prompt = self.persona_prompt
        anchor = [PERSONA_ANCHOR_ID] if persona_prompt else []
        bedrock = [BEDROCK_ID]
        delta = self.ledger.filter_new(
            session_id, [*bedrock, *anchor, *(e.id for e in entities)], (e.id for e in edges)
        )
        episode_ids, continuity = await self.recent_continuity(roots, session_id, allow_private)
        if episode_ids:
            self.ledger.mark_episodes_seen(session_id, episode_ids)
        if delta.is_empty and not discrepancies and not continuity:
            return ""  # a discrepancy is re-flagged whenever the query repeats it, ledger unchanged
        text = format_context_delta(
            entities, edges, delta, persona_prompt, discrepancies, continuity
        )
        if not delta.is_empty:  # ERG-CTX-005: keep it replayable if the client drops our prompt
            hidden = await self._private_ids() if allow_private else set()
            by_id = {e.id: e for e in edges}
            private = bool(hidden) and (
                any(i in hidden for i in delta.entity_ids)
                or any(
                    by_id[i].source_id in hidden or by_id[i].target_id in hidden
                    for i in delta.edge_ids
                    if i in by_id
                )
            )
            self.ledger.remember_context(
                session_id, text, delta.entity_ids, delta.edge_ids, private=private
            )
        return text

    async def list_entities(
        self,
        archetype: str | None = None,
        min_confidence: float | None = None,
        sort: str = "updated",
        limit: int = 20,
        offset: int = 0,
        allow_private: bool = False,
    ) -> tuple[list[dict[str, Any]], int]:
        """OBS-API-004: read-only enumeration; never touches the ledger or `touch_access`."""
        return await self.db.list_entities(archetype, min_confidence, sort, limit, offset, allow_private)

    async def list_episodes(
        self,
        *,
        query: str | None = None,
        entity: str | None = None,
        since_days: float | None = None,
        limit: int = 20,
        offset: int = 0,
        allow_private: bool = False,
    ) -> dict[str, Any]:
        """OBS-API-005: read-only episode listing; never touches the ledger or `touch_access`."""
        return await self.db.list_episodes(
            query=query, entity=entity, since_days=since_days, limit=limit, offset=offset,
            allow_private=allow_private,
        )

    async def graph_stats(self, allow_private: bool = False) -> dict[str, Any]:
        """OBS-API-004: read-only graph totals; never touches the ledger or `touch_access`."""
        return await self.db.graph_stats(allow_private)

    async def probe(self, query: str, limit: int = 5, allow_private: bool = False) -> list[dict[str, Any]]:
        """OBS-API-003: read-only recall for `query`; matches with one-hop edges, nearest/best first.

        Never touches the `SessionLedger`, never calls `touch_access` (so decay clocks and
        `access_count` stay untouched) and never reaches an upstream model. Unless `allow_private`,
        private entities and every edge touching them are omitted. `score` is the entity's
        effective retrieval priority (confidence, decayed/boosted when decay is enabled).
        """
        roots = await self.match_entities(query, allow_private, limit)
        hidden = set() if allow_private else await self._private_ids()
        now = self._clock()
        matches: list[dict[str, Any]] = []
        for root in roots:
            rows = await self.db.get_entity_subgraph(
                root.id, max_hops=1, limit=self.edge_limit, active_only=True
            )
            edges: list[dict[str, Any]] = []
            for row in rows:
                if not _is_active_edge(row) or row["source_id"] in hidden or row["target_id"] in hidden:
                    continue
                if row["source_id"] == root.id:
                    end = {"target": row["target_name"]}
                elif row["target_id"] == root.id:
                    end = {"source": row["source_name"]}
                else:
                    continue
                edges.append(
                    {"relation": row["relation"], **end, "weight": row["weight"], "confidence": row["confidence"]}
                )
            matches.append(
                {
                    "id": root.id,
                    "name": root.name,
                    "archetype": root.archetype,
                    "summary": root.summary,
                    "confidence": root.confidence,
                    "score": round(self._priority(root, now), 4),
                    "edges": edges,
                }
            )
        return matches
