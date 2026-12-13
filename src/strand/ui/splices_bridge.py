"""QML-facing switchboard, situational actions and ambient desktop alerts for strand-splice.

Exposed to QML as `splicesBridge`. This is one of the only modules (with `tray.py`) allowed to
import `strand_splice.core`; the import is lazy and optional: without `strand-splice` the bridge
reports `available == False` and every action degrades to a status message.

Every splice / config call runs on a `strand-ui-io` worker thread; results are marshalled back to
the Qt main thread through one queued signal, so the UI thread never blocks.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any, Callable

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from strand.ui.splices_actions import (
    _clip,
    _error_card,
    _headline,
    quick_lookup_task,
    run_brief_task,
    run_host_triage_task,
    run_remember_task,
    summarize_react,
)

PULSE_INTERVAL_MS = 5 * 60 * 1000
REACT_TITLE = "Strand: React"
PULSE_TITLE = "Strand: Host alert"
MAX_CARDS = 20
JOIN_TIMEOUT = 2.0
MISSING_MESSAGE = "strand-splice is not installed; the Splices tab is unavailable."

_KINDS = ("splices", "brief", "triage", "lookup", "remember", "react", "pulse")
_FEED_KINDS = ("brief", "triage", "lookup", "remember", "react")
_TITLES = {
    "brief": "Brief",
    "triage": "Host triage",
    "lookup": "Lookup",
    "remember": "Remembered",
    "react": "React",
}


def load_core() -> Any:
    """The `strand_splice.core` entry points, or None when strand-splice is not installed."""
    try:
        from strand_splice.core import SpliceOrchestrator
        from strand_splice.core.config import load_config, set_splice_enabled
        from strand_splice.core.orchestrator import discover_splices
    except ImportError:
        return None
    return SimpleNamespace(
        SpliceOrchestrator=SpliceOrchestrator,
        load_config=load_config,
        set_splice_enabled=set_splice_enabled,
        discover_splices=discover_splices,
    )


def _orchestrator() -> Any:
    core = load_core()
    if core is None:
        raise RuntimeError(MISSING_MESSAGE)
    return core.SpliceOrchestrator()


class SplicesBridge(QObject):
    """QML-facing facade. Slots return immediately; results arrive as property updates."""

    splicesChanged = Signal()
    busyChanged = Signal()
    messageChanged = Signal()
    feedChanged = Signal()
    # Desktop alert request (title, body, urgent); delivered by the tray controller.
    notificationRequested = Signal(str, str, bool)
    # Internal: worker thread -> Qt main thread (queued, the receiver lives on the main thread).
    _completed = Signal(str, int, object, object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._splices: list[dict[str, Any]] = []
        self._message = ""
        self._cards: list[dict[str, Any]] = []
        self._busy_label = ""
        self._pending: dict[str, int] = {k: 0 for k in _KINDS}
        self._tokens: dict[str, int] = {k: 0 for k in _KINDS}
        self._closed = False
        self._threads: set[threading.Thread] = set()
        self._config_lock = threading.Lock()
        self._pulse_known: set[str] = set()
        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(PULSE_INTERVAL_MS)
        self._pulse_timer.timeout.connect(self.checkPulse)
        self._completed.connect(self._on_completed)

    # -- properties --------------------------------------------------------------
    def _prop_busy(self) -> bool:
        return any(self._pending[k] for k in _FEED_KINDS)

    def _active_summary(self) -> str:
        """`2 active` when every toggleable splice is enabled, else `1 of 2 active`."""
        total = len(self._splices)
        active = sum(1 for s in self._splices if s["enabled"])
        return f"{active} active" if active == total else f"{active} of {total} active"

    available = Property(bool, lambda self: load_core() is not None, constant=True)
    splices = Property("QVariant", lambda self: list(self._splices), notify=splicesChanged)
    spliceCount = Property(int, lambda self: len(self._splices), notify=splicesChanged)
    activeCount = Property(
        int, lambda self: sum(1 for s in self._splices if s["enabled"]), notify=splicesChanged
    )
    activeSummary = Property(str, lambda self: self._active_summary(), notify=splicesChanged)
    busy = Property(bool, _prop_busy, notify=busyChanged)
    busyLabel = Property(str, lambda self: self._busy_label, notify=busyChanged)
    message = Property(str, lambda self: self._message, notify=messageChanged)
    feedCards = Property("QVariant", lambda self: list(self._cards), notify=feedChanged)

    @property
    def idle(self) -> bool:
        """True when no worker is outstanding."""
        return not any(self._pending.values())

    # -- worker plumbing ---------------------------------------------------------
    def _spawn(self, kind: str, label: str, work: Callable[[], Any]) -> None:
        if self._closed:
            return
        self._tokens[kind] += 1
        token = self._tokens[kind]
        self._pending[kind] += 1
        if kind in _FEED_KINDS:
            self._busy_label = label
        self.busyChanged.emit()

        def runner() -> None:
            try:
                payload: Any = work()
                error: Any = None
            except Exception as exc:  # a worker must never die silently
                payload, error = None, f"{type(exc).__name__}: {exc}"
            if self._closed:
                return
            try:
                self._completed.emit(kind, token, payload, error)
            except RuntimeError:  # QObject deleted during interpreter shutdown
                pass

        thread = threading.Thread(target=runner, name="strand-ui-io", daemon=True)
        self._threads.add(thread)
        thread.start()

    @Slot(str, int, object, object)
    def _on_completed(self, kind: str, token: int, payload: Any, error: Any) -> None:
        self._pending[kind] = max(0, self._pending[kind] - 1)
        if not self._prop_busy():
            self._busy_label = ""
        if kind == "splices":
            self._apply_splices(payload, error)
        elif kind == "react":  # never dropped: every trigger deserves its own verdict
            self._apply_react(payload, error)
        elif kind == "pulse":
            self._apply_pulse(payload, error)
        elif token == self._tokens[kind]:  # drop results superseded by a newer request
            self._apply_feed(kind, payload, error)
        self.busyChanged.emit()

    def _set_message(self, text: str) -> None:
        if text != self._message:
            self._message = text
            self.messageChanged.emit()

    def _require(self) -> bool:
        """False (with a status message) when strand-splice is not installed."""
        if load_core() is None:
            self._set_message(MISSING_MESSAGE)
            return False
        return True

    # -- splice switchboard ------------------------------------------------------
    @staticmethod
    def _snapshot() -> list[dict[str, Any]]:
        """Tiles for toggleable splices only; always-on verbs (brief, recall, remember...) are hidden."""
        core = load_core()
        config = core.load_config()
        found = core.discover_splices()
        return [
            {
                "name": name,
                "intent": str(getattr(found[name], "intent", "read")),
                "description": str(getattr(found[name], "description", "") or ""),
                "enabled": bool(config.is_splice_enabled(name)),
            }
            for name in sorted(found)
            if bool(getattr(found[name], "toggleable", True))
        ]

    @Slot()
    def refreshSplices(self) -> None:
        if not self._require():
            return

        def work() -> dict[str, Any]:
            with self._config_lock:
                try:
                    return {"splices": self._snapshot()}
                except Exception as exc:
                    return {"error": f"Could not list splices: {exc}"}

        self._spawn("splices", "", work)

    @Slot(str, bool)
    def toggleSplice(self, name: str, enabled: bool) -> None:
        """Persist the enabled state atomically (`set_splice_enabled`), then refresh the tiles."""
        if not self._require():
            return

        def work() -> dict[str, Any]:
            with self._config_lock:
                result: dict[str, Any] = {}
                try:
                    known = load_core().discover_splices().get(name)
                except Exception:  # discovery trouble must not block the toggle path
                    known = None
                if known is not None and not bool(getattr(known, "toggleable", True)):
                    result["error"] = f"'{name}' is always on and cannot be toggled."
                else:
                    try:
                        load_core().set_splice_enabled(name, enabled)
                    except (OSError, ValueError) as exc:
                        result["error"] = f"Could not update '{name}': {exc}"
                try:
                    result["splices"] = self._snapshot()
                except Exception as exc:
                    result.setdefault("error", f"Could not list splices: {exc}")
                return result

        self._spawn("splices", "", work)

    def _apply_splices(self, payload: Any, error: Any) -> None:
        if error or not isinstance(payload, dict):
            self._set_message(f"Could not list splices: {error or 'unknown error'}")
            return
        if "splices" in payload:
            self._splices = payload["splices"]
            self.splicesChanged.emit()
        if payload.get("error"):
            self._set_message(str(payload["error"]))

    # -- situational actions -----------------------------------------------------
    @Slot(bool)
    def runBrief(self, noLlm: bool = False) -> None:
        if not self._require():
            return

        def work() -> dict[str, Any]:
            return run_brief_task(_orchestrator, bool(noLlm))

        self._spawn("brief", "Running brief…", work)

    @Slot()
    def runHostTriage(self) -> None:
        if not self._require():
            return

        def work() -> dict[str, Any]:
            return run_host_triage_task(_orchestrator)

        self._spawn("triage", "Running host triage…", work)

    @Slot(str)
    def quickLookup(self, query: str) -> None:
        text = (query or "").strip()
        if not text:
            self._set_message("Enter a name or phrase to look up.")
            return
        if not self._require():
            return

        def work() -> dict[str, Any]:
            return quick_lookup_task(_orchestrator, text)

        self._spawn("lookup", f"Looking up “{text}”…", work)

    @Slot(str)
    def rememberNote(self, text: str) -> None:
        """Anchor an explicit note via the `remember` splice (worker thread) and card the result."""
        note = (text or "").strip()
        if not note:
            self._set_message("Enter a note to remember.")
            return
        if not self._require():
            return

        def work() -> dict[str, Any]:
            return run_remember_task(_orchestrator, note)

        self._spawn("remember", "Anchoring note…", work)

    def _apply_feed(self, kind: str, payload: Any, error: Any) -> None:
        card = payload if isinstance(payload, dict) else _error_card(str(error) if error else None)
        self._push_card(kind, card)
        self._set_message("" if card.get("ok", True) else str(card.get("error") or "Request failed"))

    def _push_card(self, kind: str, payload: dict[str, Any]) -> None:
        """Newest first; one card per kind (a fresh result replaces the stale one)."""
        card = {
            "kind": kind,
            "title": _TITLES.get(kind, kind),
            "ok": bool(payload.get("ok", True)),
            "headline": _headline(kind, payload),
            "payload": payload,
        }
        self._cards = [card] + [c for c in self._cards if c["kind"] != kind]
        del self._cards[MAX_CARDS:]
        self.feedChanged.emit()

    # -- ambient triggers & desktop alerts ---------------------------------------
    @Slot()
    def triggerReact(self) -> None:
        """Run `react` in-process; toast + feed card only when Strand has a signal."""
        if not self._require():
            return

        def work() -> dict[str, Any]:
            return summarize_react(_orchestrator().run("react", []))

        self._spawn("react", "Running react…", work)

    def _apply_react(self, payload: Any, error: Any) -> None:
        if self._closed:
            return
        if error or not isinstance(payload, dict) or not payload.get("ok"):
            reason = error or (payload.get("error") if isinstance(payload, dict) else None)
            self._set_message(f"react failed: {reason or 'unknown error'}")
            return
        if not payload.get("signal"):
            return  # [NO_SIGNAL]: stay completely silent
        self._push_card("react", payload)
        self.notificationRequested.emit(REACT_TITLE, str(payload.get("text") or ""), False)

    @Slot()
    def startPulseWatch(self) -> None:
        """Check host anomalies every five minutes (event-driven timer, idle between ticks)."""
        if not self._closed and not self._pulse_timer.isActive():
            self._pulse_timer.start()

    @Slot()
    def stopPulseWatch(self) -> None:
        self._pulse_timer.stop()

    @Slot()
    def checkPulse(self) -> None:
        if self._pending["pulse"] or load_core() is None:
            return

        def work() -> dict[str, Any]:
            outcome = _orchestrator().run("pulse", [])
            if not outcome.ok:
                return {"ok": False}
            return {"ok": True, "anomalies": [str(a) for a in outcome.data.get("anomalies") or []]}

        self._spawn("pulse", "", work)

    def _apply_pulse(self, payload: Any, error: Any) -> None:
        if self._closed or error or not isinstance(payload, dict) or not payload.get("ok"):
            return
        current = list(dict.fromkeys(payload.get("anomalies") or []))
        fresh = [a for a in current if a not in self._pulse_known]
        self._pulse_known = set(current)  # resolved anomalies may notify again if they recur
        if fresh:
            self.notificationRequested.emit(PULSE_TITLE, _clip("; ".join(fresh), 300), True)

    # -- lifecycle ---------------------------------------------------------------
    @Slot()
    def shutdown(self) -> None:
        """Stop the pulse timer, drop late results and join the workers (bounded)."""
        self._closed = True
        self._pulse_timer.stop()
        for thread in list(self._threads):
            if thread is not threading.current_thread():
                thread.join(JOIN_TIMEOUT)
        self._threads.clear()
