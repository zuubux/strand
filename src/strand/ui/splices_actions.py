"""Worker-thread situational actions and card formatters for the Splices tab.

Pure helpers split out of `splices_bridge.py`: they never import `strand_splice` themselves.
The bridge passes its own orchestrator factory in, so the lazy, optional `strand_splice.core`
import stays in `splices_bridge.py`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

LOOKUP_LIMIT = 5
LOOKUP_DAYS = 30.0


def _clip(text: Any, limit: int = 400) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _error_card(error: str | None) -> dict[str, Any]:
    return {"ok": False, "error": error or "Unknown error"}


def _outcome_error(outcome: Any) -> str | None:
    if outcome is None or outcome.ok:
        return None
    return outcome.error or outcome.error_code or "failed"


def _episode_cards(rows: Any) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        entities = [
            e.get("name") for e in row.get("entities") or [] if isinstance(e, dict) and e.get("name")
        ]
        cards.append({
            "timestamp": row.get("timestamp") or row.get("created_at") or "",
            "narrative": _clip(row.get("narrative")),
            "entities": entities,
        })
    return cards


def _match_cards(rows: Any) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        edges = [e for e in row.get("edges") or [] if isinstance(e, dict)]
        confidence = row.get("confidence")
        cards.append({
            "name": row.get("name") or "",
            "archetype": row.get("archetype") or "",
            "summary": _clip(row.get("summary")),
            "confidence": float(confidence) if isinstance(confidence, (int, float)) else -1.0,
            "relations": sorted({str(e.get("relation")) for e in edges if e.get("relation")}),
            "edgeCount": len(edges),
        })
    return cards


def _host_cards(host: Any) -> list[dict[str, Any]]:
    """One compact `{section, title, detail, alert}` card per available host section."""
    cards: list[dict[str, Any]] = []
    if not isinstance(host, dict):
        return cards
    res = host.get("resources")
    if isinstance(res, dict) and res.get("available"):
        bits = [res.get("hostname"), res.get("os")]
        if res.get("cpu_count"):
            bits.append(f"{res['cpu_count']} CPU")
        cards.append({"section": "resources", "title": "Host",
                      "detail": " · ".join(str(b) for b in bits if b), "alert": False})
    svc = host.get("services")
    if isinstance(svc, dict) and svc.get("available"):
        failed = [u.get("unit") for u in svc.get("failed") or [] if isinstance(u, dict)]
        cards.append({
            "section": "services", "title": "Services", "alert": bool(failed),
            "detail": ("Failed: " + ", ".join(str(u) for u in failed)) if failed
            else "No failed units",
        })
    cont = host.get("containers")
    if isinstance(cont, dict) and cont.get("available"):
        exited = [c.get("name") for c in cont.get("exited") or [] if isinstance(c, dict)]
        detail = f"{cont.get('engine') or 'engine'}: {len(cont.get('running') or [])} running"
        if exited:
            detail += ", exited: " + ", ".join(str(n) for n in exited)
        cards.append({"section": "containers", "title": "Containers", "detail": detail,
                      "alert": bool(exited)})
    ws = host.get("workspace")
    if isinstance(ws, dict) and ws.get("available"):
        detail = f"{ws.get('repo')}@{ws.get('branch')}"
        detail += f" · {ws.get('changed', 0)} changed, {ws.get('untracked', 0)} untracked"
        cards.append({"section": "workspace", "title": "Workspace", "detail": detail,
                      "alert": False})
    return cards


def summarize_brief(outcome: Any, *, no_llm: bool) -> dict[str, Any]:
    """Structured QML payload for a `brief` outcome."""
    if not outcome.ok:
        return _error_card(_outcome_error(outcome))
    data = outcome.data
    stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
    return {
        "ok": True,
        "noLlm": no_llm,
        "llmUsed": bool(data.get("llm_used")),
        "text": outcome.result.text if outcome.result is not None else "",
        "stats": {k: int(stats.get(k) or 0) for k in ("entities", "edges", "episodes")},
        "anomalies": [str(a) for a in data.get("anomalies") or []],
        "hostCards": _host_cards(data.get("host")),
        "episodeCards": _episode_cards(data.get("recent_episodes")),
    }


def summarize_react(outcome: Any) -> dict[str, Any]:
    """Structured payload for a `react` outcome; `signal` gates desktop alerts and the feed."""
    if not outcome.ok:
        return _error_card(_outcome_error(outcome))
    text = outcome.result.text if outcome.result is not None else ""
    return {"ok": True, "signal": bool(outcome.data.get("signal")) and bool(text), "text": text}


def summarize_triage(report: Any) -> dict[str, Any]:
    """Structured QML payload for a `TriageReport`."""
    if not report.ok:
        return _error_card(_outcome_error(report.pulse) or "Host pulse failed")
    investigations: list[dict[str, Any]] = []
    for target, outs in report.investigations.items():
        dossier, recall = outs.get("dossier"), outs.get("recall")
        investigations.append({
            "target": target,
            "dossier": _match_cards(dossier.data.get("matches")) if dossier and dossier.ok else [],
            "recall": _episode_cards(recall.data.get("matches")) if recall and recall.ok else [],
            "errors": [e for e in (_outcome_error(dossier), _outcome_error(recall)) if e],
        })
    pulse_data = report.pulse.data if report.pulse is not None else {}
    return {
        "ok": True,
        "clean": not report.anomalies,
        "anomalies": list(report.anomalies),
        "targets": list(report.targets),
        "hostCards": _host_cards(pulse_data),
        "investigations": investigations,
        "summary": report.summary or "",
        "llmUsed": report.llm_used,
    }


def summarize_lookup(query: str, results: dict[str, Any]) -> dict[str, Any]:
    """Structured QML payload for the `dossier` + `recall` quick lookup."""
    dossier, recall = results.get("dossier"), results.get("recall")
    errors = [e for e in (_outcome_error(dossier), _outcome_error(recall)) if e]
    return {
        "ok": len(errors) < max(1, len(results)),
        "query": query,
        "entities": _match_cards(dossier.data.get("matches")) if dossier and dossier.ok else [],
        "episodes": _episode_cards(recall.data.get("matches")) if recall and recall.ok else [],
        "errors": errors,
    }


def _headline(kind: str, payload: dict[str, Any]) -> str:
    """One-line summary shown on a feed card."""
    if not payload.get("ok", True):
        return _clip(payload.get("error") or "Request failed", 160)
    if kind == "triage":
        if payload.get("summary"):
            return _clip(payload["summary"], 160)
        count = len(payload.get("anomalies") or [])
        return "Host is clean" if payload.get("clean") else f"{count} anomalies"
    if kind == "lookup":
        return f"{len(payload.get('entities') or [])} entities, {len(payload.get('episodes') or [])} episodes"
    return _clip(payload.get("text"), 160)


def run_brief_task(orchestrator: Callable[[], Any], no_llm: bool) -> dict[str, Any]:
    """Run `brief` on the worker thread and summarize it for QML."""
    argv = ["--no-llm"] if no_llm else []
    return summarize_brief(orchestrator().run("brief", argv), no_llm=bool(no_llm))


def run_host_triage_task(orchestrator: Callable[[], Any]) -> dict[str, Any]:
    """Run the host triage (no LLM synthesis) and summarize it for QML."""
    return summarize_triage(orchestrator().triage_host(synthesize=False))


def quick_lookup_task(orchestrator: Callable[[], Any], text: str) -> dict[str, Any]:
    """Run the `dossier` + `recall` quick lookup for `text` and summarize it for QML."""
    calls = [
        ("dossier", "dossier", (f"--text={text}", "--limit", str(LOOKUP_LIMIT))),
        ("recall", "recall", (
            f"--query={text}", "--days", repr(LOOKUP_DAYS), "--limit", str(LOOKUP_LIMIT),
        )),
    ]
    return summarize_lookup(text, orchestrator().gather(calls))


def run_remember_task(orchestrator: Callable[[], Any], text: str) -> dict[str, Any]:
    """Run the `remember` splice for `text` on the worker thread; a crisp confirmation payload."""
    outcome = orchestrator().run("remember", ["--text", text])
    if not outcome.ok:
        return _error_card(_outcome_error(outcome))
    reply = outcome.result.text if outcome.result is not None else ""
    snippet = outcome.data.get("snippet") if isinstance(outcome.data, dict) else None
    return {"ok": True, "text": reply or "Noted.", "snippet": _clip(snippet or text, 120)}


__all__ = [
    "LOOKUP_DAYS",
    "LOOKUP_LIMIT",
    "_clip",
    "_episode_cards",
    "_error_card",
    "_headline",
    "_host_cards",
    "_match_cards",
    "_outcome_error",
    "quick_lookup_task",
    "run_brief_task",
    "run_host_triage_task",
    "run_remember_task",
    "summarize_brief",
    "summarize_lookup",
    "summarize_react",
    "summarize_triage",
]
