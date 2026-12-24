"""Tiered session history for the desktop shell (OBS-UI-019; folds OBS-UI-021). No Qt imports.

Tier 1 (hot): `SessionStore`, a capped ring buffer of the last `HOT_CAP` non-private UI
transcripts under `~/.local/share/strand/ui_sessions/` (dir `0700`, files `0600`). Private turns
and image/base64 payloads never reach disk; evicted sessions are unlinked.

Tier 2 (cold): read-only views of `memory.db`'s `episodes` (fail-closed privacy, no writes, no DDL)
that list older sessions and hydrate a **Distilled Continuity Card** (narrative + entity/edge chips).
`memory.db` never stores raw message blobs.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import threading
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from strand.db import _ACTIVE, PRIVATE_ENTITY_SQL
from strand.perms import secure_parent_dir

HOT_CAP = 20
MAX_MESSAGES = 400
MAX_SESSION_ID_LEN = 128  # mirrors `session.MAX_SESSION_ID_LEN`
OLDER_LIMIT = 30
EPISODE_SCAN_LIMIT = 600
CARD_EPISODES = 6
CARD_ENTITIES = 12
CARD_EDGES = 8
TITLE_LEN = 52
STALE_AFTER_S = 86400.0

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_DATA_URI_RE = re.compile(r"data:[\w.+-]+/[\w.+-]+;base64,[A-Za-z0-9+/=]{64,}")
_ARRAY = (
    "CASE WHEN json_valid(ep.extracted_entities) AND json_type(ep.extracted_entities) = 'array' "
    "THEN ep.extracted_entities ELSE '[]' END"
)
# Fail-closed (`allow_private=False` of `list_episodes`): a malformed list or any private entity hides the episode.
_VISIBLE_EPISODE = (
    "(json_valid(ep.extracted_entities) AND json_type(ep.extracted_entities) = 'array' AND NOT EXISTS ("
    f"SELECT 1 FROM json_each({_ARRAY}) AS j JOIN entities AS pe ON pe.id = j.value WHERE "
    + PRIVATE_ENTITY_SQL.format(t="pe")
    + "))"
)


def default_sessions_root() -> Path:
    return Path.home() / ".local" / "share" / "strand" / "ui_sessions"


def is_valid_session_id(session_id: str) -> bool:
    return 0 < len(session_id) <= MAX_SESSION_ID_LEN and _SAFE_ID_RE.match(session_id) is not None


def age_label(timestamp: float, now: float | None = None) -> str:
    """Compact relative age: `just now`, `5m ago`, `3h ago`, `2d ago`, then an ISO date."""
    delta = max(0.0, (time.time() if now is None else now) - timestamp)
    if delta < 60:
        return "just now"
    if delta < 3600:
        return f"{int(delta // 60)}m ago"
    if delta < 86400:
        return f"{int(delta // 3600)}h ago"
    if delta < 14 * 86400:
        return f"{int(delta // 86400)}d ago"
    return time.strftime("%Y-%m-%d", time.localtime(timestamp))


def _meta(timestamp: float, now: float | None) -> dict[str, Any]:
    current = time.time() if now is None else now
    return {
        "timestamp": timestamp,
        "date": time.strftime("%Y-%m-%d", time.localtime(timestamp)),
        "age": age_label(timestamp, current),
        "stale": current - timestamp >= STALE_AFTER_S,
    }


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "\u2026"


def derive_title(messages: Sequence[dict[str, Any]]) -> str:
    """Title from the first user message (attachment preamble dropped), clipped."""
    for m in messages:
        if m.get("role") != "user":
            continue
        content = str(m.get("content") or "")
        if content.startswith("[Attached files") and "\n\n" in content:
            content = content.split("\n\n", 1)[1]
        title = _clip(content, TITLE_LEN)
        if title:
            return title
    return "Untitled session"


def visible_messages(history: Iterable[dict[str, Any]]) -> list[dict[str, str]]:
    """Disk-safe transcript: turns flagged `private` are dropped, base64 data URIs are stripped."""
    out: list[dict[str, str]] = []
    for m in history:
        if m.get("private") or m.get("role") not in ("user", "assistant"):
            continue
        content = _DATA_URI_RE.sub("[image omitted]", str(m.get("content") or ""))
        out.append({"role": str(m["role"]), "content": content})
    return out[-MAX_MESSAGES:]


class SessionStore:
    """Tier 1 hot ring buffer: one `<session_id>.json` (0600) per session in a 0700 directory."""

    def __init__(self, root: Path | None = None, cap: int = HOT_CAP) -> None:
        self.root = Path(root) if root is not None else default_sessions_root()
        self.cap = max(1, int(cap))
        self._lock = threading.Lock()

    def _path(self, session_id: str) -> Path:
        return self.root / f"{session_id}.json"

    def _ensure_dir(self) -> None:
        parent = self.root.parent
        if not parent.exists():
            parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        secure_parent_dir(parent)
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(self.root, 0o700)

    def save(self, session_id: str, messages: Sequence[dict[str, str]], now: float | None = None) -> bool:
        """Persist `messages` (already private-filtered); an empty list removes the file. Evicts beyond the cap."""
        if not is_valid_session_id(session_id):
            return False
        with self._lock:
            if not messages:
                self._unlink(session_id)
                return False
            self._ensure_dir()
            stamp = time.time() if now is None else now
            old = self._read(self._path(session_id)) or {}
            payload = {
                "version": 1,
                "session_id": session_id,
                "title": derive_title(messages),
                "created": float(old.get("created", stamp)),
                "updated": stamp,
                "messages": list(messages),
            }
            fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".tmp-", suffix=".json")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh, ensure_ascii=False)
                os.chmod(tmp, 0o600)
                os.replace(tmp, self._path(session_id))
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
            self._evict()
            return True

    def load(self, session_id: str) -> list[dict[str, str]] | None:
        if not is_valid_session_id(session_id):
            return None
        data = self._read(self._path(session_id))
        msgs = data.get("messages") if data else None
        if not isinstance(msgs, list):
            return None
        return [
            {"role": m["role"], "content": str(m.get("content") or "")}
            for m in msgs
            if isinstance(m, dict) and m.get("role") in ("user", "assistant")
        ]

    def list(self, now: float | None = None) -> list[dict[str, Any]]:
        """Hot sessions, newest first, as `{sessionId, title, ...age meta}` maps."""
        rows = []
        for path in self._files():
            data = self._read(path)
            if not data or not isinstance(data.get("messages"), list) or not data["messages"]:
                continue
            try:
                updated = float(data.get("updated") or path.stat().st_mtime)
            except (OSError, ValueError):
                continue
            title = str(data.get("title") or "Untitled session")
            rows.append({"sessionId": path.stem, "title": title, "tier": "hot", **_meta(updated, now)})
        rows.sort(key=lambda r: r["timestamp"], reverse=True)
        return rows

    def delete(self, session_id: str) -> None:
        if is_valid_session_id(session_id):
            with self._lock:
                self._unlink(session_id)

    def _unlink(self, session_id: str) -> None:
        self._path(session_id).unlink(missing_ok=True)

    def _files(self) -> list[Path]:
        try:
            return [p for p in self.root.glob("*.json") if not p.name.startswith(".") and p.is_file()]
        except OSError:
            return []

    @staticmethod
    def _read(path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _evict(self) -> None:
        stamped = []
        for path in self._files():
            try:
                updated = float((self._read(path) or {}).get("updated") or path.stat().st_mtime)
            except (OSError, ValueError):
                updated = 0.0
            stamped.append((updated, path))
        stamped.sort(key=lambda t: t[0], reverse=True)
        for _, path in stamped[self.cap :]:
            path.unlink(missing_ok=True)


def _connect(db_path: Path) -> sqlite3.Connection | None:
    path = Path(db_path).expanduser()
    if not path.is_file():
        return None
    try:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1.0)
    except sqlite3.Error:
        return None


def _entity_ids(raw: str | None) -> list[int]:
    try:
        data = json.loads(raw or "[]")
    except ValueError:
        return []
    ids = data if isinstance(data, list) else []
    return list(dict.fromkeys(i for i in ids if isinstance(i, int) and not isinstance(i, bool)))


def read_older_episodes(
    db_path: Path, exclude: Iterable[str] = (), limit: int = OLDER_LIMIT, now: float | None = None
) -> list[dict[str, Any]]:
    """Tier 2 list: sessions known to the graph, newest first (read-only, fail-closed privacy)."""
    conn = _connect(db_path)
    if conn is None:
        return []
    skip = set(exclude)
    sql = (
        "SELECT ep.session_id, ep.timestamp, ep.narrative FROM episodes AS ep "
        f"WHERE {_VISIBLE_EPISODE} ORDER BY ep.timestamp DESC, ep.id DESC LIMIT ?"
    )
    try:
        rows = conn.execute(sql, (EPISODE_SCAN_LIMIT,)).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    groups: dict[str, dict[str, Any]] = {}
    for session_id, timestamp, narrative in rows:
        sid = str(session_id or "")
        if not is_valid_session_id(sid) or sid in skip:
            continue
        g = groups.setdefault(sid, {"last": float(timestamp), "count": 0, "first": ""})
        g["count"] += 1
        g["first"] = str(narrative or "")  # newest first: the last one seen is the oldest
    out = [
        {
            "sessionId": sid,
            "title": _clip(g["first"], TITLE_LEN) or "Untitled episode",
            "episodes": g["count"],
            "tier": "cold",
            **_meta(g["last"], now),
        }
        for sid, g in groups.items()
    ]
    out.sort(key=lambda r: r["timestamp"], reverse=True)
    return out[:limit]


def read_continuity_card(db_path: Path, session_id: str, now: float | None = None) -> dict[str, Any]:
    """Distilled Continuity Card for a cold session; `{}` when nothing visible remains."""
    if not is_valid_session_id(session_id):
        return {}
    conn = _connect(db_path)
    if conn is None:
        return {}
    try:
        episodes = conn.execute(
            "SELECT ep.timestamp, ep.narrative, ep.extracted_entities FROM episodes AS ep "
            f"WHERE ep.session_id = ? AND {_VISIBLE_EPISODE} ORDER BY ep.timestamp ASC, ep.id ASC",
            (session_id,),
        ).fetchall()
        if not episodes:
            return {}
        ids = sorted({i for _, _, raw in episodes for i in _entity_ids(raw)})
        entities = conn.execute(
            "SELECT e.id, e.name, e.archetype FROM entities AS e "
            "WHERE e.id IN (SELECT value FROM json_each(?)) AND NOT " + PRIVATE_ENTITY_SQL.format(t="e") + " "
            "ORDER BY e.id",
            (json.dumps(ids),),
        ).fetchall()
        visible = json.dumps([r[0] for r in entities])
        edges = conn.execute(
            "SELECT s.name, ed.relation, t.name FROM edges AS ed "
            "JOIN entities AS s ON s.id = ed.source_id JOIN entities AS t ON t.id = ed.target_id "
            "WHERE ed.source_id IN (SELECT value FROM json_each(?)) "
            "AND ed.target_id IN (SELECT value FROM json_each(?)) AND "
            + _ACTIVE.format(t="ed")
            + " ORDER BY ed.weight DESC, ed.id LIMIT ?",
            (visible, visible, CARD_EDGES),
        ).fetchall()
    except sqlite3.Error:
        return {}
    finally:
        conn.close()
    narrative = "\n".join(_clip(n, 240) for _, n, _ in episodes[-CARD_EPISODES:] if str(n or "").strip())
    return {
        "sessionId": session_id,
        "title": _clip(episodes[0][1], TITLE_LEN) or "Untitled episode",
        "narrative": narrative,
        "episodes": len(episodes),
        "entities": [{"name": str(n), "archetype": str(a)} for _, n, a in entities[:CARD_ENTITIES]],
        "edges": [
            {"source": str(s), "relation": str(r), "target": str(t), "text": f"{s} \u2014{r}\u2192 {t}"}
            for s, r, t in edges
        ],
        **_meta(float(episodes[-1][0]), now),
    }
