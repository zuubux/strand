"""SSE, grounding and mutation-header parsing plus stream pacing constants (no Qt imports)."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping

# Client-side presentation pacing (OBS-ERG-003): the socket is never throttled, only the
# drain of the in-memory buffer into the transcript.
PACE_TOKENS_PER_SEC = 67.0  # ~65-70 t/s (~270 chars/s): ~1.07 token (~4-5 chars) credit per 16 ms tick
PACE_INTERVAL_MS = 16
CHARS_PER_TOKEN = 4
MAX_WORD_CHARS = 24  # unbroken run (URL, path, base64) released at once so the pacer never stalls
GROUNDING_HEADER_NAME = "X-Strand-Grounding"
MUTATIONS_HEADER_NAME = "X-Strand-Mutations"
MUTATION_OPS = ("created", "modified", "patched", "moved", "removed")
MAX_MUTATION_RECORDS = 20
GROUNDING_RE = re.compile(r"(\w+)=(\d+)")


def parse_mutations(value: str | None) -> list[dict[str, str]]:
    """Parse the proxy's `X-Strand-Mutations` JSON header into `{path, op, backup_id}` records."""
    if not value:
        return []
    try:
        raw = json.loads(value)
    except ValueError:
        return []
    records: list[dict[str, str]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        path, op, backup_id = item.get("path"), item.get("op"), item.get("backup_id")
        if isinstance(path, str) and isinstance(backup_id, str) and backup_id and op in MUTATION_OPS:
            records.append({"path": path, "op": op, "backup_id": backup_id})
        if len(records) >= MAX_MUTATION_RECORDS:
            break
    return records


def parse_grounding(value: str | None) -> dict[str, int]:
    """Parse the proxy's `entities=2 edges=1 ...` grounding header into counts."""
    return {key: int(num) for key, num in GROUNDING_RE.findall(value or "")}


def grounding_summary(counts: Mapping[str, int]) -> str:
    """`2 entities • 1 edges` style summary of the non-zero counts."""
    return " \u2022 ".join(f"{n} {key}" for key, n in counts.items() if n)


def parse_sse_line(line: str) -> tuple[str, str]:
    """Classify one SSE line as ("token", text), ("done", ""), ("error", msg) or ("skip", "")."""
    line = line.strip()
    if not line.startswith("data:"):
        return "skip", ""
    payload = line[5:].strip()
    if payload == "[DONE]":
        return "done", ""
    try:
        data = json.loads(payload)
    except ValueError:
        return "skip", ""
    if not isinstance(data, dict):
        return "skip", ""
    err = data.get("error")
    if err:
        msg = err.get("message") if isinstance(err, dict) else str(err)
        return "error", str(msg or "upstream error")
    choices = data.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        delta = choices[0].get("delta") or {}
        content = delta.get("content") if isinstance(delta, dict) else None
        if isinstance(content, str) and content:
            return "token", content
    return "skip", ""


__all__ = [
    "CHARS_PER_TOKEN",
    "GROUNDING_HEADER_NAME",
    "GROUNDING_RE",
    "MAX_MUTATION_RECORDS",
    "MAX_WORD_CHARS",
    "MUTATIONS_HEADER_NAME",
    "MUTATION_OPS",
    "PACE_INTERVAL_MS",
    "PACE_TOKENS_PER_SEC",
    "grounding_summary",
    "parse_grounding",
    "parse_mutations",
    "parse_sse_line",
]
