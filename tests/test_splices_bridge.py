"""Offline tests: SplicesBridge switchboard, situational actions, react and pulse alerts."""

import gc
import json
import os
import stat
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import QCoreApplication, QEvent  # noqa: E402

from strand.ui import splices_bridge as sb  # noqa: E402
from strand.ui.splices_bridge import SplicesBridge  # noqa: E402
from strand_splice.core import SpliceOutcome, TriageReport  # noqa: E402
from strand_splice.core.contract import SpliceResult  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("STRAND_SOCKET_PATH", raising=False)
    return tmp_path


@pytest.fixture
def make_bridge(qapp, home):
    made = []

    def factory():
        b = SplicesBridge()
        made.append(b)
        return b

    yield factory
    for b in made:
        b.shutdown()
        b.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    gc.collect()
    QCoreApplication.processEvents()


def settle(bridge, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        if bridge.idle:
            QCoreApplication.processEvents()
            return
        time.sleep(0.005)
    raise AssertionError("workers did not finish in time")


def outcome(name, text="", **data):
    return SpliceOutcome(name, True, SpliceResult(text=text, data=data))


class FakeOrch:
    outcomes: dict = {}
    calls: list = []
    threads: list = []
    report = None
    gathered = None

    @classmethod
    def reset(cls):
        cls.outcomes, cls.calls, cls.threads = {}, [], []
        cls.report = cls.gathered = None

    def run(self, name, argv=(), *, ctx=None):
        type(self).threads.append(threading.current_thread())
        type(self).calls.append(("run", name, list(argv)))
        out = type(self).outcomes[name]
        return out.pop(0) if isinstance(out, list) else out

    def triage_host(self, *, synthesize=False, days=7.0, ctx=None):
        type(self).threads.append(threading.current_thread())
        type(self).calls.append(("triage", synthesize))
        return type(self).report

    def gather(self, calls, *, ctx=None, max_workers=4):
        type(self).threads.append(threading.current_thread())
        type(self).calls.append(("gather", [(k, n, list(a)) for k, n, a in calls]))
        return type(self).gathered


@pytest.fixture
def orch(monkeypatch):
    FakeOrch.reset()
    monkeypatch.setattr(sb, "_orchestrator", lambda: FakeOrch())
    return FakeOrch


def toasts_of(bridge):
    toasts = []
    bridge.notificationRequested.connect(lambda *a: toasts.append(a))
    return toasts


# ---- switchboard ------------------------------------------------------------------------------
def test_refresh_lists_tiles_with_metadata(make_bridge):
    b = make_bridge()
    assert b.available is True
    b.refreshSplices()
    settle(b)
    rows = {s["name"]: s for s in b.splices}
    assert set(rows) == {"pulse", "react"}  # always-on memory verbs are not toggle tiles
    for row in rows.values():
        assert set(row) == {"name", "intent", "description", "enabled"}
        assert row["enabled"] is True and row["intent"]
    assert b.spliceCount == len(rows) == b.activeCount
    assert b.activeSummary == f"{len(rows)} active"


def test_non_toggleable_splices_are_filtered_and_toggle_is_a_noop(make_bridge, home, monkeypatch):
    core = sb.load_core()
    real = core.discover_splices()
    assert {n for n, c in real.items() if not getattr(c, "toggleable", True)} >= {"brief", "remember"}
    b = make_bridge()
    b.refreshSplices()
    settle(b)
    assert [s["name"] for s in b.splices] == sorted(
        n for n, c in real.items() if getattr(c, "toggleable", True)
    )
    assert b.activeSummary == f"{b.spliceCount} active"

    cfg = home / ".config" / "strand-splice" / "config.json"
    b.toggleSplice("remember", False)
    settle(b)
    assert not cfg.exists() and "always on" in b.message
    assert "remember" not in {s["name"] for s in b.splices}

    class Fixed:
        toggleable = False

    class Plain:
        pass  # no `toggleable` attribute defaults to True

    core.discover_splices = lambda: {"hidden": Fixed(), "shown": Plain()}
    monkeypatch.setattr(sb, "load_core", lambda: core)
    b.refreshSplices()
    settle(b)
    assert [s["name"] for s in b.splices] == ["shown"]
    assert b.activeSummary == "1 active"


def test_toggle_persists_atomically_and_updates_summary(make_bridge, home):
    b = make_bridge()
    b.refreshSplices()
    settle(b)
    total = b.spliceCount
    cfg = home / ".config" / "strand-splice" / "config.json"
    assert not cfg.exists()

    b.toggleSplice("react", False)
    settle(b)
    assert json.loads(cfg.read_text())["disabled_splices"] == ["react"]
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o600
    assert stat.S_IMODE(cfg.parent.stat().st_mode) == 0o700
    assert not [p for p in cfg.parent.iterdir() if p.suffix == ".tmp"]
    assert {s["name"]: s["enabled"] for s in b.splices}["react"] is False
    assert b.activeSummary == f"{total - 1} of {total} active"

    b.toggleSplice("react", True)
    settle(b)
    assert json.loads(cfg.read_text())["disabled_splices"] == []
    assert b.activeSummary == f"{total} active"

    fresh = make_bridge()  # a new bridge reads the persisted state
    b.toggleSplice("pulse", False)
    settle(b)
    fresh.refreshSplices()
    settle(fresh)
    assert {s["name"]: s["enabled"] for s in fresh.splices}["pulse"] is False


def test_toggle_preserves_other_config_keys(make_bridge, home):
    cfg = home / ".config" / "strand-splice" / "config.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"model": "keep-me"}))
    b = make_bridge()
    b.toggleSplice("pulse", False)
    settle(b)
    data = json.loads(cfg.read_text())
    assert data["model"] == "keep-me" and data["disabled_splices"] == ["pulse"]


def test_toggle_error_is_reported_not_raised(make_bridge, monkeypatch):
    b = make_bridge()

    def boom(name, enabled):
        raise ValueError("splice name must be a non-empty string")

    core = sb.load_core()
    core.set_splice_enabled = boom
    monkeypatch.setattr(sb, "load_core", lambda: core)
    b.toggleSplice("", False)
    settle(b)
    assert "Could not update" in b.message
    assert b.spliceCount > 0  # tiles still refreshed


def test_missing_strand_splice_degrades_gracefully(make_bridge, monkeypatch):
    monkeypatch.setattr(sb, "load_core", lambda: None)
    b = make_bridge()
    toasts = toasts_of(b)
    for call in (b.refreshSplices, b.triggerReact, b.runHostTriage, b.checkPulse,
                 lambda: b.runBrief(True), lambda: b.quickLookup("x"),
                 lambda: b.toggleSplice("react", False)):
        call()
    settle(b)
    assert b.splices == [] and b.feedCards == [] and toasts == []
    assert "strand-splice is not installed" in b.message
    assert b.activeSummary == "0 active"


def test_import_failure_returns_no_core(monkeypatch):
    import builtins

    real = builtins.__import__

    def fake(name, *a, **k):
        if name.startswith("strand_splice"):
            raise ImportError(name)
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    assert sb.load_core() is None


# ---- situational actions ----------------------------------------------------------------------
def test_run_brief_builds_feed_card_on_worker_thread(make_bridge, orch):
    b = make_bridge()
    orch.outcomes["brief"] = outcome(
        "brief", "All quiet.", stats={"entities": 3, "edges": 2, "episodes": 5},
        anomalies=["x down"], llm_used=False,
    )
    b.runBrief(True)
    assert b.busy is True and b.busyLabel
    settle(b)
    assert orch.calls == [("run", "brief", ["--no-llm"])]
    assert orch.threads[0].name == "strand-ui-io" and orch.threads[0] is not threading.main_thread()
    (card,) = b.feedCards
    assert card["kind"] == "brief" and card["ok"] and card["headline"] == "All quiet."
    assert card["payload"]["stats"] == {"entities": 3, "edges": 2, "episodes": 5}
    assert card["payload"]["anomalies"] == ["x down"] and card["payload"]["noLlm"] is True
    assert b.busy is False and b.busyLabel == ""

    orch.calls.clear()
    b.runBrief(False)
    settle(b)
    assert orch.calls == [("run", "brief", [])]
    assert len(b.feedCards) == 1  # a fresh brief replaces the stale card


def test_run_brief_failure_becomes_error_card(make_bridge, orch):
    b = make_bridge()
    orch.outcomes["brief"] = SpliceOutcome("brief", False, None, error="daemon down", error_code="x")
    b.runBrief(False)
    settle(b)
    assert b.feedCards[0]["ok"] is False and b.feedCards[0]["headline"] == "daemon down"
    assert b.message == "daemon down"


def test_worker_exception_is_reported(make_bridge, orch):
    b = make_bridge()
    orch.outcomes = {}  # KeyError inside the worker
    b.runBrief(False)
    settle(b)
    assert b.feedCards[0]["ok"] is False and "KeyError" in b.message


def test_run_host_triage_card(make_bridge, orch):
    b = make_bridge()
    pulse = outcome("pulse", anomalies=["foo.service failed"],
                    services={"available": True, "failed": [{"unit": "foo.service"}]})
    dossier = outcome("dossier", matches=[{"name": "foo", "archetype": "system", "summary": "s",
                                           "confidence": 0.9, "edges": [{"relation": "runs"}]}])
    recall = outcome("recall", matches=[{"timestamp": "t", "narrative": "it broke", "entities": []}])
    orch.report = TriageReport(
        ok=True, anomalies=("foo.service failed",), targets=("foo.service",), pulse=pulse,
        investigations={"foo.service": {"dossier": dossier, "recall": recall}},
    )
    b.runHostTriage()
    settle(b)
    assert orch.calls == [("triage", False)]
    (card,) = b.feedCards
    p = card["payload"]
    assert card["kind"] == "triage" and p["clean"] is False and card["headline"] == "1 anomalies"
    assert p["hostCards"][0]["alert"] is True
    inv = p["investigations"][0]
    assert inv["target"] == "foo.service" and inv["dossier"][0]["relations"] == ["runs"]
    assert inv["recall"][0]["narrative"] == "it broke"


def test_run_host_triage_clean_and_failed(make_bridge, orch):
    b = make_bridge()
    orch.report = TriageReport(ok=True, pulse=outcome("pulse"))
    b.runHostTriage()
    settle(b)
    assert b.feedCards[0]["headline"] == "Host is clean"
    orch.report = TriageReport(ok=False, pulse=SpliceOutcome("pulse", False, None, "no probes", "x"))
    b.runHostTriage()
    settle(b)
    assert b.feedCards[0]["ok"] is False and b.message == "no probes"


def test_quick_lookup_chains_dossier_and_recall(make_bridge, orch):
    b = make_bridge()
    orch.gathered = {
        "dossier": outcome("dossier", matches=[{"name": "nginx", "archetype": "service"}]),
        "recall": outcome("recall", matches=[{"narrative": "restarted", "entities": [{"name": "nginx"}]}]),
    }
    b.quickLookup("  nginx  ")
    settle(b)
    (call,) = orch.calls
    assert call[0] == "gather"
    assert [c[:2] for c in call[1]] == [("dossier", "dossier"), ("recall", "recall")]
    assert call[1][0][2] == ["--text=nginx", "--limit", "5"]
    assert call[1][1][2] == ["--query=nginx", "--days", "30.0", "--limit", "5"]
    (card,) = b.feedCards
    assert card["kind"] == "lookup" and card["headline"] == "1 entities, 1 episodes"
    assert card["payload"]["entities"][0]["name"] == "nginx"
    assert card["payload"]["episodes"][0]["entities"] == ["nginx"]


def test_quick_lookup_blank_and_partial_failure(make_bridge, orch):
    b = make_bridge()
    b.quickLookup("   ")
    assert b.message == "Enter a name or phrase to look up." and orch.calls == []
    orch.gathered = {
        "dossier": SpliceOutcome("dossier", False, None, error="bad", error_code="x"),
        "recall": outcome("recall", matches=[]),
    }
    b.quickLookup("x")
    settle(b)
    assert b.feedCards[0]["ok"] is True and b.feedCards[0]["payload"]["errors"] == ["bad"]


def test_feed_is_newest_first_one_card_per_kind(make_bridge, orch):
    b = make_bridge()
    orch.outcomes["brief"] = outcome("brief", "b")
    orch.report = TriageReport(ok=True, pulse=outcome("pulse"))
    b.runBrief(False)
    settle(b)
    b.runHostTriage()
    settle(b)
    assert [c["kind"] for c in b.feedCards] == ["triage", "brief"]
    b.runBrief(False)
    settle(b)
    assert [c["kind"] for c in b.feedCards] == ["brief", "triage"]


def test_remember_note_runs_on_worker_and_prepends_card(make_bridge, orch):
    b = make_bridge()
    orch.outcomes["brief"] = outcome("brief", "b")
    b.runBrief(False)
    settle(b)
    orch.outcomes["remember"] = outcome("remember", "Noted: I use tabs.", snippet="I use tabs")
    b.rememberNote("  I use tabs  ")
    assert b.busy is True
    settle(b)
    assert orch.calls[-1] == ("run", "remember", ["--text", "I use tabs"])
    assert orch.threads[-1].name == "strand-ui-io"
    card = b.feedCards[0]
    assert card["kind"] == "remember" and card["title"] == "Remembered" and card["ok"]
    assert card["headline"] == "Noted: I use tabs." and card["payload"]["snippet"] == "I use tabs"
    assert [c["kind"] for c in b.feedCards] == ["remember", "brief"]


def test_remember_note_blank_failure_and_missing(make_bridge, orch, monkeypatch):
    b = make_bridge()
    b.rememberNote("   ")
    assert b.message == "Enter a note to remember." and orch.calls == []
    orch.outcomes["remember"] = SpliceOutcome("remember", False, None, error="daemon down", error_code="x")
    b.rememberNote("x")
    settle(b)
    assert b.feedCards[0]["ok"] is False and b.message == "daemon down"
    monkeypatch.setattr(sb, "load_core", lambda: None)
    b.rememberNote("y")
    assert "strand-splice is not installed" in b.message


def test_remember_slash_command_parsing():
    from strand.ui.markdown import HELP_TEXT, parse_command

    assert parse_command("/remember I prefer tabs") == ("remember", "I prefer tabs")
    assert parse_command("/remember") == ("remember", "")
    assert "/remember <note>" in HELP_TEXT


# ---- react alerts -----------------------------------------------------------------------------
def test_trigger_react_toasts_only_with_signal(make_bridge, orch):
    b = make_bridge()
    toasts = toasts_of(b)
    orch.outcomes["react"] = outcome("react", "nginx failed yesterday.", signal=True)
    b.triggerReact()
    settle(b)
    assert toasts == [("Strand: React", "nginx failed yesterday.", False)]
    assert b.feedCards[0]["kind"] == "react" and b.feedCards[0]["payload"]["signal"] is True
    assert orch.calls == [("run", "react", [])]

    toasts.clear()
    orch.outcomes["react"] = outcome("react", "[NO_SIGNAL]", signal=False)
    b.triggerReact()
    settle(b)
    assert toasts == []  # silent on [NO_SIGNAL]
    assert b.feedCards[0]["headline"] == "nginx failed yesterday."  # feed untouched


def test_trigger_react_signal_without_text_is_silent(make_bridge, orch):
    b = make_bridge()
    toasts = toasts_of(b)
    orch.outcomes["react"] = outcome("react", "", signal=True)
    b.triggerReact()
    settle(b)
    assert toasts == [] and b.feedCards == []


def test_trigger_react_failure_is_silent_but_reported(make_bridge, orch):
    b = make_bridge()
    toasts = toasts_of(b)
    orch.outcomes["react"] = SpliceOutcome("react", False, None, error="nope", error_code="x")
    b.triggerReact()
    settle(b)
    assert toasts == [] and "nope" in b.message


# ---- pulse watch ------------------------------------------------------------------------------
def test_pulse_watch_dedupes_anomalies(make_bridge, orch):
    b = make_bridge()
    toasts = toasts_of(b)
    a1 = ["failed unit: a.service"]
    orch.outcomes["pulse"] = [
        outcome("pulse", anomalies=[]),
        outcome("pulse", anomalies=a1),
        outcome("pulse", anomalies=a1),  # steady-state repeat: silent
        outcome("pulse", anomalies=a1 + ["failed unit: b.service"]),
        outcome("pulse", anomalies=[]),
        outcome("pulse", anomalies=a1),  # recurrence after resolving: alerts again
    ]
    counts = []
    for _ in range(6):
        b.checkPulse()
        settle(b)
        counts.append(len(toasts))
    assert counts == [0, 1, 1, 2, 2, 3]
    assert toasts[0] == ("Strand: Host alert", "failed unit: a.service", True)
    assert "b.service" in toasts[1][1] and "a.service" not in toasts[1][1]
    assert all(t[0] == "Strand: Host alert" and t[2] is True for t in toasts)
    assert b.feedCards == []  # pulse never touches the feed


def test_pulse_timer_is_five_minutes_and_stops(make_bridge, orch):
    b = make_bridge()
    b.startPulseWatch()
    assert b._pulse_timer.isActive() and b._pulse_timer.interval() == 5 * 60 * 1000
    b.startPulseWatch()  # idempotent
    b.stopPulseWatch()
    assert not b._pulse_timer.isActive()
    b.startPulseWatch()
    b.shutdown()
    assert not b._pulse_timer.isActive()
    b.startPulseWatch()  # closed bridges never restart the timer
    assert not b._pulse_timer.isActive()


def test_pulse_failure_does_not_notify(make_bridge, orch):
    b = make_bridge()
    toasts = toasts_of(b)
    orch.outcomes["pulse"] = SpliceOutcome("pulse", False, None, error="x", error_code="x")
    b.checkPulse()
    settle(b)
    assert toasts == []


def test_shutdown_drops_late_results(make_bridge, orch):
    b = make_bridge()
    toasts = toasts_of(b)
    orch.outcomes["react"] = outcome("react", "late", signal=True)
    b.triggerReact()
    b.shutdown()
    QCoreApplication.processEvents()
    assert toasts == []
    orch.calls.clear()
    b.triggerReact()  # closed: no new worker is spawned
    assert b.idle and orch.calls == [] and b._tokens["react"] == 1


def test_headless_modules_never_import_strand_splice():
    from pathlib import Path

    root = Path(sb.__file__).resolve().parents[1]
    for name in ("daemon.py", "proxy.py", "db.py", "resolver.py", "cli.py"):
        assert "strand_splice" not in (root / name).read_text(), name
    for path in root.glob("*.py"):
        assert "strand_splice" not in path.read_text() or path.name in {"splices_bridge.py"}, path
    bridge_text = (root / "ui" / "bridge.py").read_text()
    assert "strand_splice" not in bridge_text and "splices_bridge" not in bridge_text
