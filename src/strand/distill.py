"""Asynchronous distillation: turn a finished exchange into entities, edges and an episode."""

import inspect
from typing import Any

from .common import (
    DEFAULT_DEDUP_DISTANCE_THRESHOLD,
    MAX_SUMMARY_LEN,
    MODEL_CONFIDENCE,
    VALID_ARCHETYPES,
    aliases_of,
    is_private,
    load_metadata,
    strip_think,
)
from .db import DatabaseManager
from .grounding import (
    MODEL_ORIGIN,
    USER_CONFIDENCE,
    USER_ORIGIN,
    Extraction,
    Extractor,
    _valid_edge,
    ground_extraction,
    is_user_correction,
)
from .heuristics import (
    _corroborated_forgets,
    _narrative,
    heuristic_extract,
    is_substantive_exchange,
    strip_markdown_structure,
)
from .logging import get_logger
from .sanitize import is_secret_token, sanitize_text
from .session import DATA_URI_RE, SessionLedger
from .stopwords import is_valid_entity_name, name_tokens

logger = get_logger("distill")

DEFAULT_ARCHETYPE = "concept"

__all__ = [
    "DEFAULT_ARCHETYPE",
    "DistillationEngine",
    "Extraction",
    "Extractor",
    "MODEL_ORIGIN",
    "USER_CONFIDENCE",
    "USER_ORIGIN",
    "ground_extraction",
    "heuristic_extract",
    "is_substantive_exchange",
    "strip_markdown_structure",
]


class DistillationEngine:
    """Persists knowledge learned from a completed exchange. Never raises from `process_exchange`."""

    def __init__(
        self,
        db: DatabaseManager,
        extractor: Extractor | None = None,
        dedup_distance_threshold: float = DEFAULT_DEDUP_DISTANCE_THRESHOLD,
        ledger: SessionLedger | None = None,
    ) -> None:
        self.db = db
        self.ledger = ledger
        self.dedup_distance_threshold = dedup_distance_threshold
        self.extractor: Extractor = extractor or heuristic_extract

    async def _extract(self, query: str, response: str) -> Extraction:
        result = self.extractor(query, response)
        if inspect.isawaitable(result):
            result = await result
        return result if isinstance(result, dict) else {}

    async def _existing(self, name: str) -> tuple[int, str, str, bool] | None:
        """(id, archetype, summary, is_private) of the entity stored under exactly `name`."""
        async with self.db.conn.execute(
            "SELECT id, archetype, summary, metadata FROM entities WHERE name = ?", (name,)
        ) as cur:
            row = await cur.fetchone()
        return (row[0], row[1], row[2] or "", is_private(row[1], row[3])) if row else None

    @staticmethod
    def _provenance(item: dict[str, Any]) -> tuple[str, float]:
        """(origin, confidence) of an extracted item; unattributed items count as model-inferred."""
        origin = item.get("origin")
        if not isinstance(origin, str) or not origin.strip():
            origin = MODEL_ORIGIN
        default = USER_CONFIDENCE if origin == USER_ORIGIN else MODEL_CONFIDENCE
        try:
            confidence = float(item.get("confidence", default))
        except (TypeError, ValueError):
            confidence = default
        return origin.strip(), min(1.0, max(0.0, confidence))

    async def _upsert(
        self,
        ids: dict[str, int],
        name: str,
        archetype: Any = None,
        summary: Any = None,
        origin: str = MODEL_ORIGIN,
        confidence: float = MODEL_CONFIDENCE,
        ranks: dict[str, float] | None = None,
    ) -> int:
        """Upsert preserving stored archetype/summary unless the extraction supplies new ones.

        The database enforces provenance precedence, so a lower-confidence assertion never
        overwrites a stored higher-confidence one.
        """
        ranks = ranks if ranks is not None else {}
        if isinstance(summary, str):
            summary = summary.strip()[:MAX_SUMMARY_LEN]  # SEC-MEM-008: no raw blobs in entities.summary
        if name in ids and not (archetype or summary) and confidence <= ranks.get(name, 0.0):
            return ids[name]
        parent_id = await self._consolidate(name)
        if parent_id is not None:
            ids[name] = parent_id
            return parent_id
        ranks[name] = max(confidence, ranks.get(name, 0.0))
        summary_text = summary.strip() if isinstance(summary, str) else ""
        dup_id = await self.db.find_duplicate_entity(
            name,
            archetype if archetype in VALID_ARCHETYPES else None,
            summary_text,
            self.dedup_distance_threshold,
        )
        if dup_id is not None:
            await self.db.merge_entity_alias(dup_id, name, summary_text, origin, confidence)
            logger.debug("Merged candidate %r into existing entity id=%d as alias", name, dup_id)
            ids[name] = dup_id
            return dup_id
        existing = await self._existing(name)
        if existing and existing[3]:
            # Distillation never rewrites a private entity (archetype, summary or metadata), so a
            # public exchange can neither un-privatize it nor corrupt its flags.
            ids[name] = existing[0]
            return existing[0]
        old_archetype, old_summary = (existing[1], existing[2]) if existing else (DEFAULT_ARCHETYPE, "")
        new_archetype = archetype if archetype in VALID_ARCHETYPES else old_archetype
        new_summary = summary.strip() if isinstance(summary, str) and summary.strip() else old_summary
        ids[name] = await self.db.upsert_entity(
            name,
            new_archetype,
            new_summary,
            metadata=await self._metadata_with_aliases(name),
            origin=origin,
            confidence=confidence,
        )
        return ids[name]

    async def _consolidate(self, name: str) -> int | None:
        """Id of the single existing entity that `name` merely refers to, else None.

        A single-word candidate with no entity of its own is a reference when it equals (case-
        insensitively) a stored alias or a constituent token of exactly one multi-word entity
        ("Acme" -> "Acme X540"). The referent's `updated_at` is bumped instead of creating an
        orphan node. Ambiguous matches (several referents) are not consolidated.
        """
        folded = name.strip().casefold()
        if not folded or len(name.split()) != 1:
            return None
        async with self.db.conn.execute("SELECT id, name, metadata FROM entities") as cur:
            rows = await cur.fetchall()
        if any(row[1].casefold() == folded for row in rows):
            return None  # the entity exists under its own name; normal upsert path
        matches: list[int] = []
        for entity_id, entity_name, raw in rows:
            names = {t.casefold() for t in name_tokens(entity_name)}
            names |= {a.strip().casefold() for a in aliases_of(raw)}
            if folded in names:
                matches.append(int(entity_id))
        if len(matches) != 1:
            return None
        async with self.db.transaction() as conn:
            await conn.execute("UPDATE entities SET updated_at = CURRENT_TIMESTAMP WHERE id = ?", (matches[0],))
        logger.debug("Consolidated candidate %r into existing entity id=%d", name, matches[0])
        return matches[0]

    async def _metadata_with_aliases(self, name: str) -> dict[str, Any] | None:
        """Stored metadata merged with constituent-token aliases of a multi-word `name`.

        Returns None (leave metadata untouched) when the name yields no aliases.
        """
        tokens = name_tokens(name)
        if not tokens:
            return None
        async with self.db.conn.execute("SELECT metadata FROM entities WHERE name = ?", (name,)) as cur:
            row = await cur.fetchone()
        meta = load_metadata(row[0] if row else None)
        aliases = aliases_of(meta)
        seen = {a.casefold() for a in aliases}
        aliases += [t for t in tokens if t.casefold() not in seen]
        meta["aliases"] = aliases
        return meta

    @staticmethod
    def _connected_names(extraction: Extraction) -> set[str]:
        """Names that are an endpoint of at least one edge `process_exchange` will persist."""
        names: set[str] = set()
        for edge in extraction.get("edges") or []:
            ends = _valid_edge(edge)
            if ends:
                names |= {ends[0], ends[1]}
        return names

    async def _forget(self, names: Any) -> tuple[int, set[str]]:
        """Drop entities the user ordered forgotten.

        Returns (dropped count, casefolded names/aliases to discard from this extraction).
        Unknown names are a no-op apart from being excluded from this extraction.
        """
        blocked: set[str] = set()
        dropped = 0
        for raw in names if isinstance(names, list) else []:
            name = str(raw or "").strip()
            if not name:
                continue
            blocked.add(name.casefold())
            found = await self.db.find_entity(name)
            if found is None:
                logger.debug("User-directed forgetting: no entity matches %r; ignored", name)
                continue
            entity_id, canonical = found
            async with self.db.conn.execute("SELECT metadata FROM entities WHERE id = ?", (entity_id,)) as cur:
                row = await cur.fetchone()
            blocked.add(canonical.casefold())
            blocked |= {a.strip().casefold() for a in aliases_of(row[0] if row else None)}
            if await self.db.drop_entity(entity_id):
                dropped += 1
                if self.ledger is not None:
                    self.ledger.evict_entity(entity_id)
                logger.debug("User-directed forgetting: dropped entity '%s' (id=%d)", canonical, entity_id)
        return dropped, blocked

    async def process_exchange(self, session_id: str, query: str, response: str) -> int | None:
        """Extract and persist entities, edges and an episode; return the episode id.

        Returns None when there is nothing to record or on failure (failures are logged as
        warnings, never raised).
        """
        try:
            query, response = sanitize_text(query), sanitize_text(strip_think(response))
            # Phase 8B: media payloads are ephemeral; never let a data URI reach Model B or memory.db.
            query, response = DATA_URI_RE.sub("[image]", query), DATA_URI_RE.sub("[image]", response)
            if not is_substantive_exchange(query, response):
                logger.info("Skipped non-substantive exchange session=%r", session_id)
                return None
            logger.info("Substantive exchange session=%r; extracting", session_id)
            extraction = await self._extract(query, response)
            # Forgetting needs the user's own corroborating command in this turn's prompt.
            requested = extraction.get("forgotten_entities")
            allowed = _corroborated_forgets(query, requested)
            if isinstance(requested, list) and len(allowed) != len(requested):
                logger.warning("Ignored uncorroborated forgotten_entities session=%r", session_id)
            forgotten_count, blocked = await self._forget(allowed)
            if blocked:
                # Nothing referencing a forgotten entity may be re-created in the same turn.
                extraction = {
                    **extraction,
                    "entities": [
                        e
                        for e in extraction.get("entities") or []
                        if not (isinstance(e, dict) and str(e.get("name", "")).strip().casefold() in blocked)
                    ],
                    "edges": [
                        e
                        for e in extraction.get("edges") or []
                        if not (
                            isinstance(e, dict)
                            and {str(e.get("source", "")).strip().casefold(), str(e.get("target", "")).strip().casefold()}
                            & blocked
                        )
                    ],
                    "deprecated_edges": [
                        e
                        for e in extraction.get("deprecated_edges") or []
                        if not (
                            isinstance(e, dict)
                            and {str(e.get("source", "")).strip().casefold(), str(e.get("target", "")).strip().casefold()}
                            & blocked
                        )
                    ],
                }
            ids: dict[str, int] = {}
            ranks: dict[str, float] = {}
            candidates = [e for e in extraction.get("entities") or [] if isinstance(e, dict)]
            # Multi-word names first so single-token mentions ("Acme") consolidate into them.
            candidates.sort(key=lambda e: len(str(e.get("name", "")).split()) < 2)
            connected = self._connected_names(extraction)
            for entity in candidates:
                name = str(entity.get("name", "")).strip()
                archetype = entity.get("archetype")
                if name and not is_secret_token(name) and is_valid_entity_name(name, archetype if archetype in VALID_ARCHETYPES else DEFAULT_ARCHETYPE):
                    origin, confidence = self._provenance(entity)
                    if origin != USER_ORIGIN and name not in connected:
                        logger.debug("Dropped edge-free inferred entity %r", name)
                        continue
                    await self._upsert(
                        ids, name, entity.get("archetype"), entity.get("summary"), origin, confidence, ranks
                    )

            edge_count = 0
            for edge in extraction.get("edges") or []:
                ends = _valid_edge(edge)
                if not ends:
                    continue
                source, target, relation = ends
                origin, confidence = self._provenance(edge)
                source_id = await self._upsert(ids, source, origin=origin, confidence=confidence, ranks=ranks)
                target_id = await self._upsert(ids, target, origin=origin, confidence=confidence, ranks=ranks)
                await self.db.upsert_edge(
                    source_id,
                    target_id,
                    relation,
                    float(edge.get("weight", 1.0)),
                    origin=origin,
                    confidence=confidence,
                )
                edge_count += 1

            deprecated_count = 0
            for item in extraction.get("deprecated_edges") or []:
                ends = _valid_edge(item)
                if not ends:
                    continue
                source, target, relation = ends
                reason = str(item.get("reason") or "").strip()
                reason = sanitize_text(reason)[:MAX_SUMMARY_LEN] or "deprecated"
                # Canonical mapping: names merged/consolidated this turn, else db alias resolution.
                # PRIV-004: a stored user_explicit edge is severed only by the user's own correction.
                corroborated = is_user_correction(query, source, target)
                if await self.db.deprecate_edge(
                    ids.get(source, source),
                    ids.get(target, target),
                    relation,
                    reason,
                    protect_user_explicit=not corroborated,
                ):
                    deprecated_count += 1
                    logger.debug("Deprecated edge %r -[%s]-> %r reason=%r", source, relation, target, reason)

            narrative = sanitize_text(str(extraction.get("summary") or "").strip()) or _narrative(query, response)
            episode_id = await self.db.record_episode(session_id, narrative, sorted(set(ids.values())))
            logger.info(
                "Recorded episode id=%s session=%r entities=%d edges=%d deprecated=%d%s",
                episode_id,
                session_id,
                len(ids),
                edge_count,
                deprecated_count,
                f" forgotten={forgotten_count}" if forgotten_count else "",
            )
            return episode_id
        except Exception as exc:  # background work must never crash the app
            logger.warning("Distillation failed for session %r: %r", session_id, exc)
            return None

