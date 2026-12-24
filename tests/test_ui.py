import asyncio
import gc
import json
import os
import stat
import time
from pathlib import Path

import httpx
import pytest
from PySide6.QtCore import QCoreApplication, QEvent

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from strand.config import Config  # noqa: E402
from strand.ui import bridge as bridge_mod  # noqa: E402
from strand.ui.bridge import Bridge, parse_sse_line, resolve_endpoint, status_label  # noqa: E402


_QML_LIVE: list = []  # engines created by this test; torn down by the `_qml_teardown` fixture


def _track_qml(engine):
    """Register a QML engine so teardown runs even when the test body fails (OBS-TEST-023)."""
    _QML_LIVE.append(engine)
    return engine


def _dispose_qml(engine):
    """Hide the engine's windows and schedule its deletion now (idempotent)."""
    if engine in _QML_LIVE:
        _QML_LIVE.remove(engine)
    try:
        roots = engine.rootObjects() if hasattr(engine, "rootObjects") else []  # plain QQmlEngine: none
        for obj in roots:
            if hasattr(obj, "hide"):
                obj.hide()
        engine.deleteLater()
    except RuntimeError:
        pass  # the C++ engine is already gone


@pytest.fixture(autouse=True)
def _drain_bridges(monkeypatch):
    """Shut down every Bridge a test creates and drain posted events before it is collected.

    Worker threads and queued cross-thread signals must not outlive their Bridge, or a later
    processEvents() can deliver into a destroyed QObject (intermittent segfault).
    """
    bridges = []
    orig_init = Bridge.__init__

    def tracking_init(self, *a, **k):
        orig_init(self, *a, **k)
        bridges.append(self)

    monkeypatch.setattr(Bridge, "__init__", tracking_init)
    yield
    for b in bridges:
        for timer in (b._timer, b._distill_timer, b._strike_timer):
            timer.stop()
        b.shutdown()  # cancels workers, joins threads, removes staged copies
        b.deleteLater()
    bridges.clear()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    gc.collect()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    QCoreApplication.processEvents()
    QCoreApplication.sendPostedEvents(None, 0)
    QCoreApplication.processEvents()


@pytest.fixture(autouse=True)
def _qml_teardown(_drain_bridges):
    """Delete every tracked QML engine/window after the test, pass or fail.

    Depends on `_drain_bridges` so it tears down first: engines go before the Bridges they bind.
    """
    _QML_LIVE.clear()
    yield
    for engine in list(reversed(_QML_LIVE)):
        _dispose_qml(engine)
    _QML_LIVE.clear()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    QCoreApplication.processEvents()


def sse(*tokens, done=True):
    out = "".join(
        "data: " + json.dumps({"choices": [{"delta": {"content": t}}]}, ensure_ascii=False) + "\n\n" for t in tokens
    )
    return (out + ("data: [DONE]\n\n" if done else "")).encode("utf-8")


def make_bridge(handler, config=None):
    factory = lambda: httpx.AsyncClient(  # noqa: E731
        transport=httpx.MockTransport(handler), base_url="http://strand"
    )
    return Bridge(config=config or Config(), model="test-model", client_factory=factory)


def collect(b):
    events = []
    b.chunkReceived.connect(lambda t: events.append(("chunk", t)))
    b.streamFinished.connect(lambda: events.append(("done", None)))
    b.errorOccurred.connect(lambda m: events.append(("error", m)))
    return events


def test_parse_sse_line():
    assert parse_sse_line('data: {"choices":[{"delta":{"content":"hi"}}]}') == ("token", "hi")
    assert parse_sse_line("data: [DONE]") == ("done", "")
    assert parse_sse_line(": keepalive") == ("skip", "")
    assert parse_sse_line("data: not-json") == ("skip", "")
    assert parse_sse_line('data: {"choices":[{"delta":{"role":"assistant"}}]}') == ("skip", "")
    assert parse_sse_line('data: {"error":{"message":"overloaded"}}') == ("error", "overloaded")


def test_resolve_endpoint_uses_existing_socket(tmp_path):
    import socket

    path = str(tmp_path / "c.sock")
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(path)
    try:
        uds, base = resolve_endpoint(Config(socket_path=path))
    finally:
        srv.close()
    assert (uds, base) == (path, "http://strand")
    assert status_label(uds, base) == "Connected: c.sock"


def test_resolve_endpoint_xdg_default_and_tcp_fallback(tmp_path):
    sock = tmp_path / "strand" / "strand.sock"
    config = Config()
    assert config.effective_socket_path({"XDG_RUNTIME_DIR": str(tmp_path)}) == str(sock)
    # Missing socket file -> loopback TCP fallback.
    uds, base = resolve_endpoint(config, {"XDG_RUNTIME_DIR": str(tmp_path)})
    assert uds is None and base == "http://127.0.0.1:8088"
    assert status_label(uds, base) == "Connected: 127.0.0.1:8088"


def test_make_client_selects_uds_transport(tmp_path, monkeypatch):
    b = Bridge(config=Config(), model="m")
    b._uds_path, b._base_url = str(tmp_path / "x.sock"), "http://strand"
    seen = {}
    real = httpx.AsyncHTTPTransport

    def spy(**kw):
        seen.update(kw)
        return real(**kw)

    monkeypatch.setattr(bridge_mod.httpx, "AsyncHTTPTransport", spy)
    client = b.make_client()
    assert seen == {"uds": str(tmp_path / "x.sock")}
    asyncio.run(client.aclose())


def test_streams_chunks_and_keeps_session_and_history():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, content=sse("Hel", "lo"), headers={"content-type": "text/event-stream"})

    b = make_bridge(handler, Config(api_key="k"))
    events = collect(b)
    for text in ("first", "second"):
        b._history.append({"role": "user", "content": text})
        asyncio.run(b._stream(b.history))
    assert events == [("chunk", "Hel"), ("chunk", "lo"), ("done", None)] * 2
    bodies = [json.loads(r.content) for r in requests]
    assert {x["session_id"] for x in bodies} == {b.sessionId}
    assert requests[0].headers["x-session-id"] == b.sessionId
    assert requests[0].headers["authorization"] == "Bearer k"
    assert requests[0].url.path == "/v1/chat/completions"
    assert bodies[0]["stream"] is True and bodies[0]["model"] == "test-model"
    assert [m["content"] for m in bodies[1]["messages"]] == ["first", "Hello", "second"]


def test_chunk_split_across_network_reads():
    data = sse("héllo")
    cut = data.index("é".encode()) + 1  # split inside the multi-byte character

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield data[:cut]
            yield data[cut:]

    b = make_bridge(lambda r: httpx.Response(200, stream=Stream()))
    events = collect(b)
    asyncio.run(b._stream([{"role": "user", "content": "x"}]))
    assert events == [("chunk", "héllo"), ("done", None)]


def test_http_error_emits_error_and_rolls_back_history():
    b = make_bridge(lambda r: httpx.Response(500, text="boom"))
    events = collect(b)
    b._history.append({"role": "user", "content": "hi"})
    asyncio.run(b._stream(b.history))
    assert events == [("error", "HTTP 500: boom")]
    assert b.history == []


def test_connect_error_marks_disconnected():
    def handler(request):
        raise httpx.ConnectError("no socket")

    b = make_bridge(handler)
    events = collect(b)
    asyncio.run(b._stream([{"role": "user", "content": "x"}]))
    assert events[0][0] == "error" and "no socket" in events[0][1]
    assert b.status == "Disconnected"


def test_in_stream_error_event():
    body = sse("par", done=False) + b'data: {"error":{"message":"overloaded"}}\n\n'
    b = make_bridge(lambda r: httpx.Response(200, content=body))
    events = collect(b)
    asyncio.run(b._stream([{"role": "user", "content": "x"}]))
    assert events == [("chunk", "par"), ("error", "overloaded")]


def test_send_message_dispatches_on_worker_thread(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("ok")))
    events = collect(b)
    b.sendMessage("   ")  # ignored
    assert not b.busy
    threads = []
    orig = b._run_async
    b._run_async = lambda *a, **k: threads.append(orig(*a, **k)) or threads[-1]
    b.sendMessage("hello")
    threads[0].join(5)
    QCoreApplication.processEvents()  # deliver the queued cross-thread signals
    assert events == [("chunk", "ok"), ("done", None)]
    assert b.history == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "ok"},
    ]
    assert not b.busy


def test_check_connection_status():
    b = make_bridge(lambda r: httpx.Response(200, json={"status": "ok"}))
    asyncio.run(b._check())
    assert b.status.startswith("Connected: ")
    b2 = make_bridge(lambda r: (_ for _ in ()).throw(httpx.ConnectError("x")))
    asyncio.run(b2._check())
    assert b2.status == "Disconnected"


def test_qml_loads_offscreen(qapp):
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine

    from strand.ui.app import MAIN_QML

    b = make_bridge(lambda r: httpx.Response(200, json={}))
    engine = _track_qml(QQmlApplicationEngine())
    engine.rootContext().setContextProperty("bridge", b)
    engine.load(QUrl.fromLocalFile(str(MAIN_QML)))
    assert engine.rootObjects()
    assert engine.rootObjects()[0].property("title") == "Strand"


# ---- model resolution: explicit > STRAND_UI_MODEL > config model_default > fallback ----


def test_resolve_model_precedence():
    from strand.ui.bridge import DEFAULT_MODEL, resolve_model

    cfg = Config(model_default="gemini-3.6-flash")
    assert resolve_model(cfg, {"STRAND_UI_MODEL": "env-m"}, explicit="arg-m") == "arg-m"
    assert resolve_model(cfg, {"STRAND_UI_MODEL": "env-m"}) == "env-m"
    assert resolve_model(cfg, {"STRAND_UI_MODEL": "  "}) == "gemini-3.6-flash"
    assert resolve_model(cfg, {}) == "gemini-3.6-flash"
    assert resolve_model(Config(), {}) == DEFAULT_MODEL


def test_bridge_uses_persisted_model_default(qapp, monkeypatch):
    monkeypatch.delenv("STRAND_UI_MODEL", raising=False)
    cfg = Config(model_default="gemini-3.6-flash")
    assert Bridge(config=cfg).modelName == "gemini-3.6-flash"
    monkeypatch.setenv("STRAND_UI_MODEL", "override")
    assert Bridge(config=cfg).modelName == "override"


# ---- slash commands, session reset, abort, input history, drawer -----------------------


def test_parse_command():
    from strand.ui.bridge import parse_command

    assert parse_command("/new") == ("new", "")
    assert parse_command("  /Private   ON ") == ("private", "ON")
    assert parse_command("/model gemini-3.6-flash") == ("model", "gemini-3.6-flash")
    assert parse_command("hello /new") is None
    assert parse_command("/etc/hosts is a file") is None  # paths are normal prompts
    assert parse_command("/") is None


def test_new_conversation_resets_session_and_history(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("ok")))
    seen = []
    b.sessionChanged.connect(lambda: seen.append(b.sessionId))
    resets = []
    b.conversationReset.connect(lambda: resets.append(1))
    old = b.sessionId
    b._history.append({"role": "user", "content": "x"})
    b.newConversation()
    assert b.sessionId != old and b.sessionId.startswith("ui-")
    assert seen == [b.sessionId] and resets == [1]
    assert b.history == []
    assert b.diagnostics["sessionId"] == b.sessionId


def test_run_command_new_private_model(qapp):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, content=sse("ok"))

    b = make_bridge(handler)
    old = b.sessionId
    assert b.runCommand("/new") and b.sessionId != old
    assert b.runCommand("hello") == ""  # not a command: caller sends it upstream
    assert b.runCommand("/private") .startswith("Private mode is off")
    assert b.runCommand("/private maybe").startswith("Private mode is off")
    assert not b.privateMode

    asyncio.run(b._stream([{"role": "user", "content": "a"}]))
    assert "x-strand-allow-private" not in requests[-1].headers
    assert b.runCommand("/private on") and b.privateMode
    asyncio.run(b._stream([{"role": "user", "content": "a"}]))
    assert requests[-1].headers["x-strand-allow-private"] == "true"
    assert b.runCommand("/private OFF") and not b.privateMode
    asyncio.run(b._stream([{"role": "user", "content": "a"}]))
    assert "x-strand-allow-private" not in requests[-1].headers

    assert "test-model" in b.runCommand("/model")
    assert "gemini-x" in b.runCommand("/model  gemini-x ")
    assert b.modelName == "gemini-x"
    asyncio.run(b._stream([{"role": "user", "content": "a"}]))
    assert json.loads(requests[-1].content)["model"] == "gemini-x"
    assert "Unknown command /bogus" in b.runCommand("/bogus")
    assert len(requests) == 4  # commands never hit the transport


def test_commands_are_never_sent_upstream(qapp):
    requests = []
    b = make_bridge(lambda r: requests.append(r) or httpx.Response(200, content=sse("ok")))
    for text in ("/new", "/private on", "/model m2", "/help", "/nope"):
        assert b.runCommand(text)
    assert requests == [] and b.history == []


def test_input_history_navigation(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("ok")))
    assert b.historyPrevious() == "" and b.historyNext() == ""
    for text in ("one", "two", "three"):
        b._remember(text)
    b._remember("three")  # consecutive duplicate ignored
    assert [b.historyPrevious() for _ in range(4)] == ["three", "two", "one", "one"]
    assert [b.historyNext() for _ in range(3)] == ["two", "three", ""]
    assert b.historyNext() == ""
    assert b.historyPrevious() == "three"  # restarts from the newest


def test_diagnostics_record_latest_turn(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("Hel", "lo")))
    changed = []
    b.diagnosticsChanged.connect(lambda: changed.append(1))
    assert b.diagnostics["outcome"] == "" and b.diagnostics["promptChars"] == 0
    asyncio.run(b._stream([{"role": "user", "content": "hello!"}]))
    d = b.diagnostics
    assert d["promptChars"] == 6 and d["replyChars"] == 5 and d["outcome"] == "ok"
    assert d["latencyMs"] >= d["firstTokenMs"] >= 0
    assert d["model"] == "test-model" and d["transport"].startswith(("unix:", "tcp:"))
    assert changed
    asyncio.run(b._stream([{"role": "user", "content": "x"}]))
    b2 = make_bridge(lambda r: httpx.Response(500, text="boom"))
    asyncio.run(b2._stream([{"role": "user", "content": "x"}]))
    assert b2.diagnostics["outcome"] == "error"


def test_diagnostics_fiber_telemetry_metrics(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("Hel", "lo", "!")))
    d = b.diagnostics
    assert d["throughput"] == "0.0 t/s" and d["ttft_ms"] == 0 and d["total_ms"] == 0
    asyncio.run(b._stream([{"role": "user", "content": "hello!"}]))
    d = b.diagnostics
    assert d["token_count"] == 3
    assert d["total_ms"] >= d["ttft_ms"] >= 0
    assert d["throughput"].endswith(" t/s") and float(d["throughput"].split()[0]) > 0


def test_diagnostics_transport_reports_mode(tmp_path):
    import socket as socketlib

    path = str(tmp_path / "m.sock")
    srv = socketlib.socket(socketlib.AF_UNIX)
    srv.bind(path)
    try:
        os.chmod(path, 0o600)
        b = Bridge(config=Config(socket_path=path), model="m")
        assert b.diagnostics["transport"] == f"unix:{path} (0600)"
    finally:
        srv.close()


def test_transport_property_reports_socket_path(tmp_path):
    import socket as socketlib

    path = str(tmp_path / "c.sock")
    srv = socketlib.socket(socketlib.AF_UNIX)
    srv.bind(path)
    try:
        b = Bridge(config=Config(socket_path=path), model="m")
        assert b.transport == f"unix:{path}"
    finally:
        srv.close()
    assert Bridge(config=Config(socket_path=str(tmp_path / "none")), model="m").transport.startswith("tcp:")


class _HangingStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield sse("par", done=False)
        await asyncio.sleep(30)
        yield b""


def _wait(predicate, timeout=5.0):
    import time

    end = time.time() + timeout
    while time.time() < end and not predicate():
        QCoreApplication.processEvents()
        time.sleep(0.01)
    return predicate()


def test_abort_stops_stream_keeps_partial_and_frees_input(qapp):
    b = make_bridge(lambda r: httpx.Response(200, stream=_HangingStream()))
    events = collect(b)
    aborted = []
    b.streamAborted.connect(lambda: aborted.append(1))
    assert b.abort() is False  # nothing running
    b.sendMessage("hello")
    assert _wait(lambda: any(e[0] == "chunk" for e in events))
    assert b.busy and b.abort() is True
    assert _wait(lambda: not b.busy)
    QCoreApplication.processEvents()
    assert aborted == [1]
    assert not any(e[0] in ("done", "error") for e in events)
    assert b.history[-1] == {"role": "assistant", "content": "par"}
    assert b.diagnostics["outcome"] == "aborted"


def test_new_conversation_during_stream_aborts_and_keeps_new_session_clean(qapp):
    b = make_bridge(lambda r: httpx.Response(200, stream=_HangingStream()))
    events = collect(b)
    b.sendMessage("hello")
    assert _wait(lambda: any(e[0] == "chunk" for e in events))
    b.newConversation()
    assert _wait(lambda: not b.busy)
    QCoreApplication.processEvents()
    assert b.history == []  # the aborted turn did not leak into the new session


def test_split_markdown_code_fences():
    from strand.ui.bridge import split_markdown

    segs = split_markdown("Intro\n```python\nprint(1)\n```\nOutro")
    assert [(s["code"], s["lang"], s["text"]) for s in segs] == [
        (False, "", "Intro"),
        (True, "python", "print(1)"),
        (False, "", "Outro"),
    ]
    open_fence = split_markdown("a\n```\npartial")  # mid-stream: still a code block
    assert [(s["code"], s["text"]) for s in open_fence] == [(False, "a"), (True, "partial")]
    assert split_markdown("no code") == [{"code": False, "lang": "", "text": "no code"}]
    assert split_markdown("") == []


def test_geometry_roundtrip_with_qsettings(qapp, tmp_path):
    from PySide6.QtCore import QSettings

    from strand.ui import app as app_mod

    class Rect:
        def intersects(self, other):
            return True

    class Screen:
        def availableGeometry(self):
            return Rect()

    class Win:
        def __init__(self, geom=(10, 20, 800, 600)):
            self.geom = geom

        x = lambda self: self.geom[0]  # noqa: E731
        y = lambda self: self.geom[1]  # noqa: E731
        width = lambda self: self.geom[2]  # noqa: E731
        height = lambda self: self.geom[3]  # noqa: E731
        minimumWidth = lambda self: 420  # noqa: E731
        minimumHeight = lambda self: 360  # noqa: E731
        screen = lambda self: Screen()  # noqa: E731

        def setGeometry(self, *geom):
            self.geom = geom

    settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    assert app_mod.restore_geometry(Win(), settings) is False  # nothing saved yet
    app_mod.save_geometry(Win((11, 22, 900, 700)), settings)
    reopened = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    fresh = Win((0, 0, 1, 1))
    assert app_mod.restore_geometry(fresh, reopened) is True
    assert fresh.geom == (11, 22, 900, 700)
    settings.setValue(app_mod.GEOMETRY_KEY, [0, 0, 10, 10])  # below the minimum size
    assert app_mod.restore_geometry(Win(), settings) is False
    settings.setValue(app_mod.GEOMETRY_KEY, "garbage")
    assert app_mod.restore_geometry(Win(), settings) is False


def test_size_persistence_roundtrip_and_clamp(qapp, tmp_path):
    from PySide6.QtCore import QSettings

    from strand.ui import app as app_mod

    class Win:
        def __init__(self, w=800, h=700):
            self.w, self.h = w, h

        width = lambda self: self.w  # noqa: E731
        height = lambda self: self.h  # noqa: E731

        def setWidth(self, v):
            self.w = v

        def setHeight(self, v):
            self.h = v

    path = str(tmp_path / "size.ini")
    settings = QSettings(path, QSettings.Format.IniFormat)
    blank = Win(1, 1)
    assert app_mod.restore_size(blank, settings) is False  # nothing saved
    assert (blank.w, blank.h) == (780, 1020)
    app_mod.save_size(Win(910, 730), settings)
    reopened = QSettings(path, QSettings.Format.IniFormat)  # proves the sync() flush
    fresh = Win(1, 1)
    assert app_mod.restore_size(fresh, reopened) is True
    assert (fresh.w, fresh.h) == (910, 730)
    app_mod.save_size(Win(10, 20), settings)
    small = Win(1, 1)
    assert app_mod.restore_size(small, settings) is True
    assert (small.w, small.h) == (app_mod.MIN_WIDTH, app_mod.MIN_HEIGHT)
    settings.setValue(app_mod.WIDTH_KEY, "junk")
    assert app_mod.restore_size(Win(), settings) is False


def test_restore_window_wayland_skips_position_and_survives_errors(qapp, tmp_path):
    from PySide6.QtCore import QSettings

    from strand.ui import app as app_mod

    class Win:
        w, h = 1, 1
        positioned = False

        def setWidth(self, v):
            self.w = v

        def setHeight(self, v):
            self.h = v

        def setGeometry(self, *a):
            self.positioned = True

        def minimumWidth(self):
            raise RuntimeError("compositor rejected")

    settings = QSettings(str(tmp_path / "w.ini"), QSettings.Format.IniFormat)
    settings.setValue(app_mod.WIDTH_KEY, 900)
    settings.setValue(app_mod.HEIGHT_KEY, 800)
    settings.setValue(app_mod.GEOMETRY_KEY, [5, 5, 900, 800])
    win = Win()
    app_mod.restore_window(win, settings, "wayland")
    assert (win.w, win.h) == (900, 800) and not win.positioned
    win = Win()
    app_mod.restore_window(win, settings, "xcb")  # positioning raises: swallowed, size kept
    assert (win.w, win.h) == (900, 800)


class _ExplodingStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield sse("par", done=False)
        raise RuntimeError("boom during teardown")


def test_unexpected_stream_exception_is_isolated(qapp):
    b = make_bridge(lambda r: httpx.Response(200, stream=_ExplodingStream()))
    events = collect(b)
    b.sendMessage("hello")
    assert _wait(lambda: any(e[0] == "error" for e in events))
    assert _wait(lambda: not b.busy)
    assert b.history == []  # rolled back like any failed turn


def test_abort_after_loop_closed_is_silent(qapp):
    class DeadLoop:
        def call_soon_threadsafe(self, fn):
            raise RuntimeError("Event loop is closed")

    b = make_bridge(lambda r: httpx.Response(200))
    b._busy = True
    b._loop, b._task = DeadLoop(), type("T", (), {"cancel": lambda self: None})()
    assert b.abort() is True  # no exception escapes
    b._busy = False


def _load_window(b):
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine

    from strand.ui.app import MAIN_QML

    engine = _track_qml(QQmlApplicationEngine())
    engine.rootContext().setContextProperty("bridge", b)
    engine.load(QUrl.fromLocalFile(str(MAIN_QML)))
    assert engine.rootObjects()
    return engine, engine.rootObjects()[0]


def test_qml_hotkey_actions_and_telemetry_tab(qapp):
    from PySide6.QtCore import QMetaObject

    b = _telemetry_bridge(200, True)  # configured upstream key: no welcome wizard
    engine, win = _load_window(b)
    assert win.property("settingsOpen") is False  # hidden by default
    assert win.property("drawerOpen") is None  # slide-out retired
    QMetaObject.invokeMethod(win, "toggleTelemetry")  # what Ctrl+D triggers
    assert win.property("settingsOpen") is True and win.property("settingsTab") == 2
    QMetaObject.invokeMethod(win, "toggleTelemetry")  # already on Telemetry: closes
    assert win.property("settingsOpen") is False
    QMetaObject.invokeMethod(win, "toggleTelemetry")
    QMetaObject.invokeMethod(win, "handleEscape")  # Esc closes the modal
    assert win.property("settingsOpen") is False
    # The corner holds only the cog; the wave glyph button and drawer scrim are gone.
    assert win.findChild(object, "settingsButton") is not None
    assert win.findChild(object, "telemetryButton") is None
    assert win.findChild(object, "drawerDismiss") is None
    assert win.findChild(object, "drawer") is None

    old = b.sessionId
    QMetaObject.invokeMethod(win, "newSession")  # what Ctrl+L triggers
    assert b.sessionId != old

    input_item = win.findChild(object, "messageInput")
    input_item.setProperty("text", "draft")
    QMetaObject.invokeMethod(win, "handleEscape")  # idle Esc clears the input
    assert input_item.property("text") == ""
    b.shutdown()


def test_qml_slash_command_is_handled_locally(qapp):
    from PySide6.QtCore import QMetaObject

    requests = []
    b = make_bridge(lambda r: requests.append(r) or httpx.Response(200, content=sse("ok")))
    engine, win = _load_window(b)
    input_item = win.findChild(object, "messageInput")
    assert input_item is not None
    input_item.setProperty("text", "/model gemini-3.6-flash")
    QMetaObject.invokeMethod(win, "send")
    assert b.modelName == "gemini-3.6-flash"
    assert input_item.property("text") == ""
    assert b.history == [] and requests == []


def test_qml_note_bubbles_do_not_collapse(qapp):
    """Local /help and /private feedback must wrap at a sane width, not one word per line."""
    from PySide6.QtCore import QMetaObject, Qt, Q_ARG
    from strand.ui.bridge import HELP_TEXT

    b = make_bridge(lambda r: httpx.Response(200, json={}))
    engine, win = _load_window(b)
    win.setWidth(760)
    win.setHeight(640)
    win.show()
    for text in (b.runCommand("/help"), b.runCommand("/private on"), "ok"):
        QMetaObject.invokeMethod(win, "note", Qt.ConnectionType.DirectConnection, Q_ARG("QVariant", text))
    for _ in range(5):
        QCoreApplication.processEvents()

    def walk(item):
        for child in item.childItems():
            yield child
            yield from walk(child)

    bubbles = [i for i in walk(win.contentItem()) if i.objectName() == "bubble"]
    assert len(bubbles) == 3
    by_len = sorted(bubbles, key=lambda i: i.property("naturalWidth"))
    short, medium, long_ = by_len[0], by_len[1], by_len[2]
    list_width = 760 - 2
    for bubble in bubbles:
        assert 60 <= bubble.width() <= list_width  # valid, bounded by the list
    assert long_.width() >= 400  # the long help text uses the available width
    assert long_.width() > 4 * short.width() or short.width() >= 120
    # Wrapped, so it is several lines tall but nowhere near one-word-per-line.
    words = len(HELP_TEXT.split())
    line_height = 14 * 1.2
    assert long_.height() < words * line_height * 0.5
    assert long_.height() > 2 * line_height  # it did wrap into multiple lines
    win.hide()


def _wait_for_reply(win, bridge, object_name, timeout=10.0):
    """Pump events until the streamed reply is fully rendered; return the `object_name` items.

    Early-exit replacement for the old fixed 4 s polls: it returns as soon as the reply has
    finished streaming (bridge idle, pacing buffer empty) and at least one item with
    `object_name` exists, then runs a few more passes so layout settles. Fails on `timeout`.
    """
    import time

    def items():
        return [i for i in _walk(win.contentItem()) if i.objectName() == object_name]

    assert _wait(lambda: not bridge.busy and bridge.buffered == 0 and bool(items()), timeout), (
        f"reply never rendered an {object_name!r} (busy={bridge.busy}, buffered={bridge.buffered})"
    )
    for _ in range(5):  # let the TextMetrics-driven width bindings settle
        QCoreApplication.processEvents()
        time.sleep(0.01)
    return items()


def test_qml_assistant_prose_bubble_hugs_content(qapp):
    """Short replies shrink to a pill; long ones clamp to 78% of the list and wrap."""
    from PySide6.QtCore import QMetaObject

    def widths(reply):
        b = make_bridge(lambda r: httpx.Response(200, content=sse(reply)))
        engine, win = _load_window(b)
        win.setWidth(1100)
        win.setHeight(900)
        win.show()
        win.findChild(object, "messageInput").setProperty("text", "hi")
        QMetaObject.invokeMethod(win, "send")
        found = [i.width() for i in _wait_for_reply(win, b, "assistantBubble")]
        _dispose_qml(engine)
        return found

    (short,) = widths("Ok")
    (medium,) = widths("Abraham Lincoln was born in 1809.")
    (long_,) = widths("word " * 200)
    assert short < 100
    assert short < medium < long_
    assert medium < 400
    assert 700 < long_ <= 1100 * 0.78


def test_qml_assistant_prose_is_mouse_selectable(qapp):
    """Assistant prose is a read-only TextEdit with mouse selection enabled."""
    from PySide6.QtCore import QMetaObject

    b = make_bridge(lambda r: httpx.Response(200, content=sse("Selectable **reply**.")))
    engine, win = _load_window(b)
    win.setWidth(1100)
    win.setHeight(900)
    win.show()
    win.findChild(object, "messageInput").setProperty("text", "hi")
    QMetaObject.invokeMethod(win, "send")
    prose = _wait_for_reply(win, b, "assistantProse")
    assert prose
    for item in prose:
        assert item.property("readOnly") is True
        assert item.property("selectByMouse") is True
    win.hide()


def test_shutdown_cancels_hanging_stream_and_joins_worker(qapp):
    class Hang(httpx.AsyncByteStream):
        async def __aiter__(self):
            await asyncio.sleep(60)
            yield b""

    b = make_bridge(lambda r: httpx.Response(200, stream=Hang()))
    threads = []
    orig = b._run_async
    b._run_async = lambda *a, **k: threads.append(orig(*a, **k)) or threads[-1]
    b.sendMessage("hello")
    import time

    deadline = time.time() + 5
    while not b._workers and time.time() < deadline:
        time.sleep(0.01)
    assert threads[0].is_alive()
    b.shutdown()
    assert not threads[0].is_alive()
    assert not b._workers
    b.shutdown()  # idempotent


def test_shutdown_stops_its_own_timers_and_is_idempotent(qapp):
    """OBS-TEST-023: `shutdown()` owns the pacing, distilling and strike timers."""
    b = make_bridge(lambda r: httpx.Response(200, content=sse("ok")))
    b._timer.start()
    b._begin_distilling()
    b._begin_strike()
    assert b._timer.isActive() and b._distill_timer.isActive() and b._strike_timer.isActive()
    b.shutdown()
    assert not (b._timer.isActive() or b._distill_timer.isActive() or b._strike_timer.isActive())
    b.shutdown()  # idempotent


def test_shutdown_without_workers_is_noop(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("ok")))
    b.shutdown()


def _walk(item):
    for child in item.childItems():
        yield child
        yield from _walk(child)


def test_qml_typography_cascade_and_turn_geometry(qapp):
    from PySide6.QtCore import QMetaObject, Qt, Q_ARG

    b = make_bridge(lambda r: httpx.Response(200, json={}))
    engine, win = _load_window(b)
    win.setWidth(760)
    win.setHeight(640)
    win.show()
    assert win.property("monoFamilies").toVariant() == ["JetBrains Mono", "Fira Code", "monospace"]
    assert win.property("uiFamilies").toVariant()[1:] == ["Inter", "-apple-system", "Segoe UI", "Noto Sans", "sans-serif"]
    assert win.property("narrativeLineHeight") == 1.65
    assert win.property("uiFamily") and win.property("monoFamily")
    QMetaObject.invokeMethod(win, "note", Qt.ConnectionType.DirectConnection, Q_ARG("QVariant", "ok"))
    for _ in range(5):
        QCoreApplication.processEvents()
    notes = [i for i in _walk(win.contentItem()) if i.objectName() == "bubble"]
    assert len(notes) == 1 and notes[0].x() < 40  # left-aligned, unboxed
    win.hide()


def test_qml_diff_helpers(qapp):
    from PySide6.QtCore import QMetaObject, Qt, Q_ARG, Q_RETURN_ARG

    b = make_bridge(lambda r: httpx.Response(200, json={}))
    engine, win = _load_window(b)
    diff = "--- a/src/x.py\n+++ b/src/x.py\n@@ -1 +1 @@\n-old <1>\n+new"

    def call(name, *args):
        return QMetaObject.invokeMethod(
            win, name, Qt.ConnectionType.DirectConnection, Q_RETURN_ARG("QVariant"),
            *[Q_ARG("QVariant", a) for a in args],
        )

    assert call("diffTitle", diff) == "src/x.py"
    assert call("isDiff", "diff", "") is True and call("isDiff", "python", "x") is False
    html = call("diffHtml", diff)
    assert "#f87171\">-old &lt;1&gt;" in html and "#34d399\">+new" in html


# ---- Settings modal: config bridge and extractor probe ----


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for var in bridge_mod.load_config.__globals__["ENV_VARS"].values():
        monkeypatch.delenv(var, raising=False)
    return tmp_path


def test_get_config_defaults_and_file(qapp, home):
    b = make_bridge(lambda r: httpx.Response(200, json={}))
    cfg = b.getConfig()
    assert cfg["persona_prompt"] == ""
    assert cfg["upstream_url"] == "https://api.openai.com/v1"
    assert cfg["decay_enabled"] is True
    assert "fail_closed_private" not in cfg  # immutable bedrock invariant, not a setting (SEC-UI-009)
    assert cfg["redact_secrets"] is True
    assert cfg["upstream_api_key_set"] is False
    assert "upstream_api_key" not in cfg  # the secret is never handed to QML
    path = home / ".config" / "strand" / "config.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"model_default": "m1", "upstream_api_key": "sk-x"}))
    cfg = b.getConfig()
    assert cfg["model_default"] == "m1"
    assert cfg["upstream_api_key_set"] is True


def test_save_config_atomic_modes_and_merge(qapp, home):
    b = make_bridge(lambda r: httpx.Response(200, json={}))
    path = home / ".config" / "strand" / "config.json"
    assert b.saveConfig({"persona_prompt": "  Dry wit.  ", "decay_enabled": True, "bogus": 1}) is True
    data = json.loads(path.read_text())
    assert data == {"persona_prompt": "Dry wit.", "decay_enabled": True}
    assert (path.stat().st_mode & 0o777) == 0o600
    assert (path.parent.stat().st_mode & 0o777) == 0o700
    assert b.saveConfig({"upstream_api_key": "sk-1", "redact_secrets": False}) is True
    assert b.saveConfig({"upstream_api_key": "", "model_default": "m2"}) is True  # blank keeps key
    data = json.loads(path.read_text())
    assert data["upstream_api_key"] == "sk-1"
    assert data["persona_prompt"] == "Dry wit."
    assert data["redact_secrets"] is False and data["model_default"] == "m2"
    assert (path.stat().st_mode & 0o777) == 0o600
    assert [p.name for p in path.parent.iterdir()] == ["config.json"]  # no temp leftovers
    assert b.getConfig()["redact_secrets"] is False
    assert b.saveConfig({"fail_closed_private": False}) is True  # unknown key: ignored
    assert "fail_closed_private" not in json.loads(path.read_text())


def test_save_config_rejects_bad_input_and_corrupt_file(qapp, home):
    b = make_bridge(lambda r: httpx.Response(200, json={}))
    assert b.saveConfig({"decay_enabled": "maybe"}) is False
    path = home / ".config" / "strand" / "config.json"
    assert not path.exists()
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    assert b.saveConfig({"persona_prompt": "x"}) is False
    assert path.read_text() == "{not json"  # never clobbers an unreadable file


def _probe(handler, url):
    factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))  # noqa: E731
    b = Bridge(config=Config(), model="m", probe_factory=factory)
    results = []
    b.extractorStatusChanged.connect(lambda ok, msg: results.append((ok, msg)))
    asyncio.run(b._probe_extractor(url))
    return results


def test_extractor_probe_success_fallback_and_failures(qapp):
    seen = []

    def ok(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={"data": []})

    assert _probe(ok, "http://127.0.0.1:1234/v1/") == [(True, "Connected")]
    assert seen == ["http://127.0.0.1:1234/v1/models"]

    def only_v1(request):
        return httpx.Response(200 if request.url.path == "/v1/models" else 404)

    assert _probe(only_v1, "http://127.0.0.1:1234") == [(True, "Connected")]
    assert _probe(lambda r: httpx.Response(500), "http://h/v1") == [(False, "HTTP 500")]

    def timeout(request):
        raise httpx.ConnectTimeout("slow")

    assert _probe(timeout, "http://h") == [(False, "Timed out")]

    def refuse(request):
        raise httpx.ConnectError("no")

    assert _probe(refuse, "http://h") == [(False, "Unreachable: ConnectError")]
    assert _probe(ok, "  ") == [(False, "Enter an http(s) URL")]


def test_test_extractor_slot_emits_signal_from_worker(qapp):
    import time

    from PySide6.QtCore import QCoreApplication

    factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200)))  # noqa: E731
    b = Bridge(config=Config(), model="m", probe_factory=factory)
    results = []
    b.extractorStatusChanged.connect(lambda ok, msg: results.append((ok, msg)))
    b.testExtractor("http://h/v1")
    deadline = time.time() + 5
    while not results and time.time() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    b.shutdown()
    assert results == [(True, "Connected")]


def test_qml_settings_modal_open_close(qapp, home):
    from PySide6.QtCore import QMetaObject

    # A configured engine: on first run the Welcome Card suppresses the Settings modal.
    b = make_bridge(lambda r: httpx.Response(200, json={}), config=Config(upstream_api_key="k"))
    engine, win = _load_window(b)
    modal = win.findChild(object, "settingsModal")
    assert modal is not None and modal.property("visible") is False
    assert win.property("settingsOpen") is False
    QMetaObject.invokeMethod(win, "openSettings")
    assert win.property("settingsOpen") is True and modal.property("visible") is True
    QMetaObject.invokeMethod(win, "handleEscape")  # what Esc triggers
    assert win.property("settingsOpen") is False
    QMetaObject.invokeMethod(win, "openSettings")
    QMetaObject.invokeMethod(win, "closeSettings")  # backdrop / ✕ handler
    assert win.property("settingsOpen") is False


def _load_window_with_splices(b, sb):
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine

    from strand.ui.app import MAIN_QML

    engine = _track_qml(QQmlApplicationEngine())
    engine.rootContext().setContextProperty("bridge", b)
    engine.rootContext().setContextProperty("splicesBridge", sb)
    engine.load(QUrl.fromLocalFile(str(MAIN_QML)))
    assert engine.rootObjects()
    return engine, engine.rootObjects()[0]


def _fake_splices_bridge():
    """A QObject stub with the `splicesBridge` surface SplicesTab.qml reads (no timers, no threads)."""
    from PySide6.QtCore import Property, QObject, Slot

    class FakeSplices(QObject):
        def __init__(self):
            super().__init__()
            self.calls = []
            self.items = [
                {"name": "brief", "intent": "read", "description": "Situational brief", "enabled": True},
                {"name": "react", "intent": "write", "description": "Reactive signal", "enabled": False},
            ]
            self.cards = [
                {"kind": "brief", "title": "Brief", "ok": False, "headline": "boom",
                 "payload": {"ok": False, "error": "boom"}},
                {"kind": "lookup", "title": "Lookup", "ok": True, "headline": "0 entities, 0 episodes",
                 "payload": {"ok": True, "query": "x", "entities": [], "episodes": [], "errors": []}},
            ]

        available = Property(bool, lambda self: True, constant=True)
        splices = Property("QVariant", lambda self: self.items, constant=True)
        spliceCount = Property(int, lambda self: 2, constant=True)
        activeCount = Property(int, lambda self: 1, constant=True)
        activeSummary = Property(str, lambda self: "1 of 2 active", constant=True)
        busy = Property(bool, lambda self: False, constant=True)
        busyLabel = Property(str, lambda self: "", constant=True)
        message = Property(str, lambda self: "", constant=True)
        feedCards = Property("QVariant", lambda self: self.cards, constant=True)

        @Slot()
        def refreshSplices(self):
            self.calls.append(("refresh",))

        @Slot(str, bool)
        def toggleSplice(self, name, enabled):
            self.calls.append(("toggle", name, enabled))

        @Slot(str)
        def rememberNote(self, text):
            self.calls.append(("remember", text))

        @Slot(str)
        def quickLookup(self, query):
            self.calls.append(("lookup", query))

        @Slot(bool)
        def runBrief(self, no_llm=False):
            self.calls.append(("brief", no_llm))

        @Slot()
        def runHostTriage(self):
            self.calls.append(("triage",))

    return FakeSplices()


def test_app_identity_is_strand():
    from strand.ui import app as app_mod
    from strand.ui import tray as tray_mod

    assert app_mod.SETTINGS_APP == "strand"
    assert tray_mod.instance_name() == f"strand-{os.getuid()}"
    src = Path(app_mod.__file__).read_text()
    assert 'setApplicationName("Strand")' in src and 'setDesktopFileName("strand")' in src


def test_entrypoints_and_desktop_file():
    import tomllib

    root = Path(__file__).resolve().parents[1]
    scripts = tomllib.loads((root / "pyproject.toml").read_text())["project"]["scripts"]
    assert scripts["strand"] == "strand.ui.app:main"
    assert scripts["strand-core"] == "strand.cli:main"
    assert scripts["strand-workbench"] == "strand.ui.app:main"
    desktop = (root / "packaging" / "desktop" / "strand.desktop").read_text()
    for line in ("Name=Strand", "Exec=strand", "Icon=strand", "StartupWMClass=strand",
                 "Terminal=false", "Categories=Utility;Development;"):
        assert line in desktop.splitlines()
    assert "NoDisplay" not in desktop
    assert not (root / "packaging" / "desktop" / "strand-workbench.desktop").exists()
    assert "strand-workbench" not in (root / "packaging" / "systemd" / "strand.service").read_text()


def test_qml_calibration_tabs_without_splices_bridge(qapp, home):
    from PySide6.QtCore import QMetaObject, Q_ARG

    b = make_bridge(lambda r: httpx.Response(200, json={}), config=Config(upstream_api_key="k"))
    engine, win = _load_window(b)  # no `splicesBridge` context property: must not raise
    assert win.property("settingsTab") == 0
    QMetaObject.invokeMethod(win, "openSettings")
    assert win.findChild(object, "settingsTabBar") is not None
    QMetaObject.invokeMethod(win, "selectSettingsTab", Q_ARG("QVariant", 1))
    assert win.property("settingsTab") == 1
    host = win.findChild(object, "splicesTabHost")
    assert host is not None and host.property("visible") is True
    assert host.property("bridgeReady") is False
    assert win.findChild(object, "splicesUnavailable").property("visible") is True
    QMetaObject.invokeMethod(win, "handleEscape")
    assert win.property("settingsOpen") is False
    QMetaObject.invokeMethod(win, "openSettings")
    assert win.property("settingsTab") == 0  # reopening starts on Calibration
    b.shutdown()


def test_qml_splices_tab_with_bridge(qapp, home):
    from PySide6.QtCore import Q_ARG, QMetaObject

    sb = _fake_splices_bridge()
    b = make_bridge(lambda r: httpx.Response(200, json={}), config=Config(upstream_api_key="k"))
    engine, win = _load_window_with_splices(b, sb)
    QMetaObject.invokeMethod(win, "openSettings")
    assert ("refresh",) in sb.calls  # opening the modal refreshes the splices
    sb.calls.clear()
    QMetaObject.invokeMethod(win, "selectSettingsTab", Q_ARG("QVariant", 1))
    assert sb.calls == [("refresh",)]  # switching to the Splices tab refreshes again
    host = win.findChild(object, "splicesTabHost")
    assert host.property("bridgeReady") is True and host.property("visible") is True
    badge = win.findChild(object, "activeBadge")
    assert badge is not None and badge.property("label") == "1 of 2 active"
    assert len(host.property("spliceList")) == 2 and len(host.property("feed")) == 2
    assert win.findChild(object, "lookupField").property("placeholderText") == "Quick lookup: entity or phrase..."
    assert win.findChild(object, "noLlmBox") is not None and win.findChild(object, "spliceGrid") is not None
    anchor = win.findChild(object, "anchorField")
    assert anchor.property("placeholderText") == "Anchor a note into memory..."
    sb.calls.clear()
    anchor.setProperty("text", "I use tabs")
    QMetaObject.invokeMethod(host, "anchorNote")
    assert sb.calls == [("remember", "I use tabs")] and anchor.property("text") == ""
    QMetaObject.invokeMethod(host, "anchorNote")  # blank input is not dispatched
    assert sb.calls == [("remember", "I use tabs")]
    assert win.findChild(object, "splicesUnavailable").property("visible") is False
    QMetaObject.invokeMethod(win, "handleEscape")
    assert win.property("settingsOpen") is False


def test_remember_command_feedback_and_parse(qapp, home):
    b = make_bridge(lambda r: httpx.Response(200, json={}), config=Config(upstream_api_key="k"))
    from strand.ui.markdown import parse_command

    assert parse_command("/remember a b") == ("remember", "a b")
    assert b.rememberText("/remember  a b ") == "a b" and b.rememberText("/new") == ""
    assert b.rememberText("plain") == ""
    assert "a b" in b.runCommand("/remember a b")
    assert "Usage" in b.runCommand("/remember")
    b.shutdown()


def test_extractor_model_read_and_save(qapp, home):
    b = make_bridge(lambda r: httpx.Response(200, json={}))
    assert b.getConfig()["extractor_model"] == ""
    assert b.saveConfig({"extractor_model": "  qwen2.5:3b "}) is True
    path = home / ".config" / "strand" / "config.json"
    assert json.loads(path.read_text())["extractor_model"] == "qwen2.5:3b"
    assert b.getConfig()["extractor_model"] == "qwen2.5:3b"
    assert b.saveConfig({"extractor_url": "http://127.0.0.1:11434/v1"}) is True
    assert b.getConfig()["extractor_model"] == "qwen2.5:3b"  # merge keeps it


@pytest.mark.parametrize(
    ("segment", "enabled", "days", "whisper"),
    [
        ("horizonSprint", True, 7.0, "Fast-moving work: unreferenced strands drop from active recall after ~2–3 weeks."),
        ("horizonBalanced", True, 30.0, "Standard working memory: unreferenced strands fade from active recall after ~2–3 months unless mentioned."),
        ("horizonPermanent", False, None, "Static archive: time is paused and all strands keep their baseline weight indefinitely."),
    ],
)
def test_qml_decay_horizon_segments_persist(qapp, home, segment, enabled, days, whisper):
    from PySide6.QtCore import QMetaObject

    b = make_bridge(lambda r: httpx.Response(200, json={}))
    engine, win = _load_window(b)
    assert win.findChild(object, "decayBox") is None  # checkbox replaced
    QMetaObject.invokeMethod(win, "openSettings")
    if segment == "horizonSprint":  # start from a different state so the click must change it
        assert b.saveConfig({"decay_enabled": False}) is True
    win.findChild(object, segment).click()
    path = home / ".config" / "strand" / "config.json"
    data = json.loads(path.read_text())
    assert data["decay_enabled"] is enabled
    if days is not None:
        assert data["decay_half_life_days"] == days
    assert win.findChild(object, "horizonWhisper").property("text") == whisper
    assert (path.stat().st_mode & 0o777) == 0o600
    cfg = b.getConfig()
    assert cfg["decay_enabled"] is enabled
    assert cfg["decay_half_life_days"] == (days if days is not None else 30.0)


def test_save_config_decay_half_life_validation(qapp, home):
    b = make_bridge(lambda r: httpx.Response(200, json={}))
    assert b.saveConfig({"decay_enabled": True, "decay_half_life_days": 7}) is True
    path = home / ".config" / "strand" / "config.json"
    assert json.loads(path.read_text()) == {"decay_enabled": True, "decay_half_life_days": 7.0}
    for bad in (0, -1, "nan", "abc"):
        assert b.saveConfig({"decay_half_life_days": bad}) is False
    assert json.loads(path.read_text())["decay_half_life_days"] == 7.0


# -- OBS-ERG-003 pacing / OBS-UI-002 hybrid blocks / grounding pulse ---------------------
def test_pacing_buffer_accumulates_and_drains_on_timer(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("x")))
    events = collect(b)
    for word in ("alpha ", "beta ", "gamma ", "delta "):
        b._relay(b._generation, True, word)
    assert events == [("chunk", "alpha ")] and b.buffered == 3  # first token shows at once
    b._tick()
    b._tick()
    drained = "".join(t for kind, t in events if kind == "chunk")
    assert drained.startswith("alpha ") and b.buffered < 3
    for _ in range(200):
        b._tick()
    assert b.buffered == 0
    assert "".join(t for kind, t in events) == "alpha beta gamma delta "
    b._deliver_end(b._generation, True, b.streamFinished)
    assert events[-1] == ("done", None) and not b._timer.isActive()


def test_flush_stream_dumps_full_buffer_immediately(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("x")))
    events = collect(b)
    for word in ("one ", "two ", "three "):
        b._relay(b._generation, True, word)
    assert events == [("chunk", "one ")] and b.buffered == 2
    assert b.flush_stream() == len("two three ")
    assert b.buffered == 0
    assert "".join(t for _, t in events) == "one two three "
    assert b.flush_stream() == 0  # idempotent on an empty buffer


def test_default_pace_is_about_67_tps_with_small_per_tick_slices(qapp):
    assert bridge_mod.PACE_TOKENS_PER_SEC == 67.0
    b = make_bridge(lambda r: httpx.Response(200, content=sse("x")))
    assert b._pace_tps == 67.0
    events = collect(b)
    b._relay(b._generation, True, "t0 ")  # first token shows at once
    for _ in range(200):
        b._relay(b._generation, True, "tok ")  # one token per chunk
    ticks = round(1000 / bridge_mod.PACE_INTERVAL_MS)  # ~1 second of ticks
    for _ in range(ticks):
        b._tick()
    shown = 200 - b.buffered  # tokens drained in ~1 second
    assert 62 <= shown <= 72  # ~65-70 tokens/s (energetic, ~270 chars/s)
    drained_chars = sum(len(t) for k, t in events if k == "chunk") - len("t0 ")
    assert 3.5 <= drained_chars / ticks <= 5.5  # ~4-5 characters per 16 ms tick
    assert b.flush_stream() == 4 * (200 - shown)
    assert b.buffered == 0


def test_paced_ticks_release_whole_words(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("x")))
    events = collect(b)
    text = "The quick **brown** fox jumps over `lazy` dogs while streaming smoothly "
    b._relay(b._generation, True, "t0 ")
    for i in range(0, len(text), 7):  # arbitrary socket chunking splits words
        b._relay(b._generation, True, text[i : i + 7])
    for _ in range(100):
        b._tick()
    chunks = [t for k, t in events if k == "chunk"][1:]
    assert chunks and "".join(chunks) == text
    assert all(c[-1].isspace() for c in chunks)  # every tick ends on a word boundary
    assert all(not c[0].isspace() or c.strip() == "" for c in chunks[:1])


def test_word_boundary_drain_keeps_average_pace_and_flush(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("x")))
    events = collect(b)
    words = "alpha beta gamma delta epsilon zeta eta theta iota kappa "
    b._relay(b._generation, True, "t0 ")
    total = 0
    for _ in range(40):
        b._relay(b._generation, True, words)
        total += len(words)
    ticks = round(1000 / bridge_mod.PACE_INTERVAL_MS)
    for _ in range(ticks):
        b._tick()
    drained = sum(len(t) for k, t in events if k == "chunk") - len("t0 ")
    expected = bridge_mod.PACE_TOKENS_PER_SEC * bridge_mod.CHARS_PER_TOKEN
    assert abs(drained - expected) <= 0.1 * expected  # ~67 t/s (~270 chars/s)
    assert b.flush_stream() == total - drained
    assert b.buffered == 0


def test_long_unbroken_string_drains_without_stalling(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("x")))
    events = collect(b)
    blob = "A" * 100
    b._relay(b._generation, True, "t0 ")
    b._relay(b._generation, True, blob)
    for _ in range(200):
        b._tick()
    chunks = [t for k, t in events if k == "chunk"][1:]
    assert "".join(chunks) == blob and b.buffered == 0
    assert all(len(c) <= bridge_mod.MAX_WORD_CHARS for c in chunks)


def test_paced_turn_defers_finish_until_drained_and_flush_completes_it(qapp):
    import time

    b = make_bridge(lambda r: httpx.Response(200, content=sse(*[f"w{i} " for i in range(30)])))
    events = collect(b)
    threads = []
    orig = b._run_async
    b._run_async = lambda *a, **k: threads.append(orig(*a, **k)) or threads[-1]
    try:
        b.sendMessage("go")
        threads[0].join(5)
        QCoreApplication.processEvents()
        assert b.busy and ("done", None) not in events  # worker done, UI still draining
        b.flush_stream()
        QCoreApplication.processEvents()
        assert events[-1] == ("done", None) and not b.busy
        assert "".join(t for k, t in events if k == "chunk") == "".join(f"w{i} " for i in range(30))
        assert b.history[-1]["content"] == "".join(f"w{i} " for i in range(30))
    finally:
        b.shutdown()
        if b._timer.isActive():
            b._timer.stop()
        QCoreApplication.processEvents()
        QCoreApplication.sendPostedEvents(None, 0)


def test_pacing_disabled_is_passthrough(qapp):
    factory = lambda: httpx.AsyncClient(  # noqa: E731
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=sse("a", "b"))), base_url="http://strand"
    )
    b = Bridge(config=Config(), model="m", client_factory=factory, pace_tps=0)
    events = collect(b)
    asyncio.run(b._stream([{"role": "user", "content": "x"}], paced=True))
    assert events == [("chunk", "a"), ("chunk", "b"), ("done", None)]


def test_reset_discards_buffered_chunks(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("x")))
    events = collect(b)
    b._relay(b._generation, True, "shown ")
    b._relay(b._generation, True, "stale ")
    assert b.buffered == 1
    b.newConversation()
    assert b.buffered == 0 and b.flush_stream() == 0
    assert [e for e in events if e[0] == "chunk"] == [("chunk", "shown ")]


def test_grounding_pulse_from_proxy_header_settles_on_first_token(qapp):
    from strand.proxy import GROUNDING_HEADER
    from strand.ui.bridge import GROUNDING_HEADER_NAME, grounding_summary, parse_grounding

    assert GROUNDING_HEADER == GROUNDING_HEADER_NAME
    assert parse_grounding("entities=2 edges=1 directives=0") == {"entities": 2, "edges": 1, "directives": 0}
    assert grounding_summary(parse_grounding("entities=2 edges=1 directives=0")) == "2 entities \u2022 1 edges"

    pulses = []
    headers = {"content-type": "text/event-stream", GROUNDING_HEADER: "entities=2 edges=1"}
    b = make_bridge(lambda r: httpx.Response(200, content=sse("hi"), headers=headers))
    b.groundingChanged.connect(lambda: pulses.append(b.groundingPulse))
    asyncio.run(b._stream([{"role": "user", "content": "x"}]))
    assert pulses[0] is True and pulses[-1] is False and b.groundingSummary == "2 entities \u2022 1 edges"

    ungrounded = make_bridge(lambda r: httpx.Response(200, content=sse("hi"), headers={GROUNDING_HEADER: "entities=0 edges=0"}))
    seen = []
    ungrounded.groundingChanged.connect(lambda: seen.append(ungrounded.groundingPulse))
    asyncio.run(ungrounded._stream([{"role": "user", "content": "x"}]))
    assert True not in seen


def test_proxy_emits_grounding_header():
    from strand import proxy

    assert proxy._delta_log_fields("") == "entities=0 edges=0"
    assert proxy.GROUNDING_HEADER == "X-Strand-Grounding"


def test_split_blocks_hybrid_layout():
    from strand.ui.bridge import split_blocks

    text = (
        "Here you go.\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\nMiddle.\n"
        "```python\nprint(1)\n```\nname: x\nport: 8088\nmode: fast\nDone!"
    )
    kinds = [(b["kind"], b["code"]) for b in split_blocks(text)]
    assert kinds == [
        ("prose", False), ("table", False), ("prose", False),
        ("code", True), ("data", True), ("prose", False),
    ]
    # Two key: value lines in prose stay conversational.
    assert [b["kind"] for b in split_blocks("Note: this\nTip: that")] == ["prose"]
    assert split_blocks("") == []


def test_split_blocks_splits_paragraphs_into_bubbles():
    from strand.ui.bridge import operator_name, split_blocks

    text = (
        "First thought.\nSame paragraph.\n\nSecond thought.\n\n\nThird thought.\n"
        "```py\na = 1\n\nb = 2\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\nOutro."
    )
    blocks = split_blocks(text)
    assert [(b["kind"], b["text"]) for b in blocks] == [
        ("prose", "First thought.\nSame paragraph."),
        ("prose", "Second thought."),
        ("prose", "Third thought."),
        ("code", "a = 1\n\nb = 2"),
        ("table", "| a | b |\n|---|---|\n| 1 | 2 |"),
        ("prose", "Outro."),
    ]
    assert operator_name({"STRAND_UI_OPERATOR": " Alice "}) == "Alice"
    assert operator_name({"STRAND_UI_OPERATOR": ""})


def test_split_blocks_marks_trailing_question_as_pivot():
    from strand.ui.bridge import split_blocks

    blocks = split_blocks("Redis is fast.\n\nIt also persists.\n\nWant me to sketch the schema?")
    assert [(b["kind"], b["is_pivot"]) for b in blocks] == [
        ("prose", False), ("prose", False), ("prose", True),
    ]
    # Closing markup after the question mark still counts; a mid-paragraph `?` does not.
    assert split_blocks("Which one do you **prefer?**")[0]["is_pivot"] is True
    assert split_blocks("Why? Because it is cheap.")[0]["is_pivot"] is False
    # Technical canvas blocks are never pivots, even when their text ends in `?`.
    cards = split_blocks("```\nwhy?\n```\n\n| a | b? |\n|---|---|\n| 1 | 2? |")
    assert [(b["kind"], b["is_pivot"]) for b in cards] == [("code", False), ("table", False)]


def test_qml_assistant_flow_bubble_hugs_and_tab_flushes(qapp, home):
    from PySide6.QtCore import QMetaObject, Qt

    b = make_bridge(lambda r: httpx.Response(200, json={}))
    engine, win = _load_window(b)
    win.setWidth(900)
    win.setHeight(640)
    win.show()
    assert win.property("assistantFamily") and win.property("assistantFamily") != win.property("monoFamily")
    QMetaObject.invokeMethod(win, "flushStream", Qt.ConnectionType.DirectConnection)  # idle: no-op
    win.hide()


def test_split_blocks_neutralizes_markdown_images():
    from strand.ui.bridge import neutralize_images, split_blocks

    blocks = split_blocks("Look ![alt](http://evil.com/img.png?t=secret) and ![](https://evil.com/p.png)\n\n![ref][r]")
    joined = "\n".join(b["text"] for b in blocks)
    assert "![" not in joined
    assert "evil.com" not in joined
    assert "secret" not in joined
    assert "Look [image: alt] and [image]" in joined
    assert neutralize_images("![a (x)](http://e.com/a_(1).png) tail") == "[image: a (x)] tail"
    # Fenced code is shown verbatim: it is never rendered as Markdown.
    code = split_blocks("```\n![alt](http://evil.com/x.png)\n```")
    assert code[0]["kind"] == "code"


def test_split_blocks_preserves_links_and_formatting():
    from strand.ui.bridge import split_blocks

    text = "See [click here](https://example.com) for **bold** and `code`.\n\n- one\n- two\n\n```py\nx = 1\n```"
    blocks = split_blocks(text)
    assert blocks[0]["text"] == "See [click here](https://example.com) for **bold** and `code`."
    assert blocks[1]["text"] == "- one\n- two"
    assert (blocks[2]["kind"], blocks[2]["text"]) == ("code", "x = 1")


def test_egress_guard_installs_on_engine(qapp):
    from PySide6.QtQml import QQmlEngine

    from strand.ui.app import install_egress_guard

    engine = _track_qml(QQmlEngine())
    factory = install_egress_guard(engine)
    assert factory is not None
    assert engine.networkAccessManager() is not None


def test_is_configured_and_configure_engine_gemini(qapp, home):
    import stat

    b = make_bridge(lambda r: httpx.Response(200, json={}))
    assert b.isConfigured is False
    assert b.configureEngine("gemini", "  ", "") is False  # key required, file untouched
    assert not (home / ".config" / "strand" / "config.json").exists()
    assert b.configureEngine("gemini", "AIza-test", "") is True
    path = home / ".config" / "strand" / "config.json"
    data = json.loads(path.read_text())
    assert data["upstream_api_key"] == "AIza-test" and data["model_default"] == "gemini-3.6-flash"
    assert "generativelanguage.googleapis.com" in data["upstream_url"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert b.isConfigured is True and b.modelName == "gemini-3.6-flash"
    assert b.configureEngine("bogus", "k", "m") is False


def test_configure_engine_ollama(qapp, home, monkeypatch):
    from strand import config as config_mod

    monkeypatch.setattr(config_mod, "detect_ollama_model", lambda timeout=1.5: "")
    b = make_bridge(lambda r: httpx.Response(200, json={}))
    assert b.configureEngine("ollama", "", "") is False  # nothing local to connect to
    monkeypatch.setattr(config_mod, "detect_ollama_model", lambda timeout=1.5: "llama3.2:3b")
    assert b.configureEngine("ollama", "", "") is True
    assert b.isConfigured is True and b.modelName == "llama3.2:3b"
    assert json.loads((home / ".config" / "strand" / "config.json").read_text())["upstream_url"] == "http://127.0.0.1:11434/v1"


def test_qml_welcome_card_first_run(qapp, home):
    b = make_bridge(lambda r: httpx.Response(200, json={}))
    engine, win = _load_window(b)
    card = win.findChild(object, "welcomeCard")
    assert card is not None and card.property("visible") is True
    assert win.property("welcomeActive") is True


def test_qml_welcome_card_provider_selector(qapp, home):
    b = make_bridge(lambda r: httpx.Response(200, json={}))
    engine, win = _load_window(b)
    box = win.findChild(object, "welcomeProviderBox")
    assert box is not None and box.property("count") == 6 and box.property("currentIndex") == 0
    assert win.findChild(object, "welcomeOllama") is None  # old static buttons are gone
    win.setProperty("wizardStep", 2)  # the engine picker lives on Plate 2
    key = win.findChild(object, "welcomeKeyEdit")
    assert key.property("visible") is True and key.property("placeholderText") == "API key"
    model = win.findChild(object, "welcomeModelBox")
    assert model.property("editable") is True and model.property("editText") == "gemini-3.6-flash"
    assert win.findChild(object, "welcomeEndpointEdit").property("visible") is False
    assert win.findChild(object, "welcomeProbeStatus") is not None


def test_qml_no_welcome_card_when_configured(qapp, home):
    b = make_bridge(lambda r: httpx.Response(200, json={}), config=Config(upstream_api_key="k"))
    engine, win = _load_window(b)
    assert win.property("welcomeActive") is False
    assert win.findChild(object, "welcomeCard").property("visible") is False


# -- 3-beat conduit: grounding strike / distilling lifecycle -------------------------------
def test_distilling_set_on_stream_finish_and_clears_after_timeout(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("hi")))
    seen = []
    b.distillingChanged.connect(lambda: seen.append(b.distilling))
    assert b.distilling is False and not b._distill_timer.isActive()
    b.streamFinished.emit()
    assert b.distilling is True and b._distill_timer.isActive()
    assert b._distill_timer.isSingleShot() and b._distill_timer.interval() == 1800
    b._distill_timer.timeout.emit()
    assert b.distilling is False and seen == [True, False]


def test_distilling_real_timeout_fires(qapp):
    import time

    b = make_bridge(lambda r: httpx.Response(200, content=sse("hi")))
    b._distill_timer.setInterval(20)
    b.streamFinished.emit()
    assert b.distilling is True
    deadline = time.monotonic() + 2
    while b.distilling and time.monotonic() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.005)
    assert b.distilling is False and not b._distill_timer.isActive()


def test_distilling_cleared_by_new_turn_and_abort(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("hi")))
    seen = []
    b.distillingChanged.connect(lambda: seen.append(b.distilling))
    b.streamFinished.emit()
    assert b.distilling is True
    b.sendMessage("next")
    assert b.distilling is False and not b._distill_timer.isActive()
    for t in list(b._workers):
        t.join(2)
    b._end_strike()
    b._distill_timer.stop()
    b._set_distilling(False)
    seen.clear()
    b.streamFinished.emit()
    b.streamAborted.emit()
    assert b.distilling is False and not b._distill_timer.isActive()
    assert seen == [True, False]


def test_distilling_is_notifying_bool_property(qapp):
    meta = Bridge.staticMetaObject
    prop = meta.property(meta.indexOfProperty("distilling"))
    assert prop.typeName() == "bool" and prop.hasNotifySignal()
    assert prop.notifySignal().name().data().decode() == "distillingChanged"


def test_grounding_strike_on_submit_clears_on_first_chunk(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("hi")))
    seen = []
    b.groundingActiveChanged.connect(lambda: seen.append(b.grounding))
    assert b.grounding is False
    b._begin_strike()
    assert b.grounding is True and b._strike_timer.interval() == 150
    b._emit_text("x")
    assert b.grounding is False and seen == [True, False]


def test_send_message_activates_grounding(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("hi")))
    b.sendMessage("hello")
    assert b.grounding is True
    b._end_strike()
    for t in list(b._workers):
        t.join(2)


def test_conduit_glyph_wired_in_qml(qapp):
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine

    from strand.ui.app import MAIN_QML

    b = make_bridge(lambda r: httpx.Response(200, json={}))
    engine = _track_qml(QQmlApplicationEngine())
    engine.rootContext().setContextProperty("bridge", b)
    engine.load(QUrl.fromLocalFile(str(MAIN_QML)))
    win = engine.rootObjects()[0]
    glyph = win.findChild(object, "brandDot")
    assert glyph is not None
    qml = (MAIN_QML.parent / "ConduitGlyph.qml").read_text()
    assert "layer.enabled: true" in qml and "layer.smooth: true" in qml
    assert glyph.property("active") is False  # idle: nothing animating
    assert win.findChild(object, "weaveGlyph") is None  # corner buttons stay static
    b.streamFinished.emit()
    assert glyph.property("ingress") is True and glyph.property("active") is True
    assert glyph.property("tint").name() == "#f59e0b"
    assert glyph.property("head") == 1 - glyph.property("phase")  # reverse polarity
    b._distill_timer.timeout.emit()
    assert glyph.property("active") is False and glyph.property("ingress") is False
    assert glyph.property("tint").name() == "#38bdf8" and glyph.property("phase") == 0


def _run_probe(handler, url, key="", provider=""):
    factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))  # noqa: E731
    b = Bridge(config=Config(), model="m", probe_factory=factory)
    statuses = []
    b.probeStatusChanged.connect(lambda: statuses.append(b.probeStatus))
    b.probeModels(url, key, provider)
    assert b.probeStatus == "probing" and b.isProbingModels is True
    import time

    deadline = time.time() + 5
    while b.isProbingModels and time.time() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    b.shutdown()
    return b, statuses


def test_probe_models_openai_filters_non_chat(qapp):
    seen = []

    def handler(request):
        seen.append((str(request.url), request.headers.get("authorization")))
        ids = ["gpt-4o", "text-embedding-3-small", "whisper-1", "tts-1", "dall-e-3", "bge-m3", "omni-moderation-latest", "gpt-4o-mini"]
        return httpx.Response(200, json={"data": [{"id": i} for i in ids]})

    b, statuses = _run_probe(handler, "https://h/v1/", "sk-x", "custom")
    assert seen == [("https://h/v1/models", "Bearer sk-x")]
    assert b.availableModels == ["gpt-4o-mini", "gpt-4o"]
    assert b.probeStatus == "success" and b.isProbingModels is False
    assert statuses == ["probing", "success"]


def test_probe_models_sorts_fast_first(qapp):
    ids = ["gpt-4o", "gemini-3.6-flash", "o1", "gemini-3.5-flash-lite", "gpt-4o-mini"]
    handler = lambda r: httpx.Response(200, json={"data": [{"id": i} for i in ids]})  # noqa: E731
    b, _ = _run_probe(handler, "https://h/v1", "", "custom")
    assert b.availableModels == ["gemini-3.5-flash-lite", "gpt-4o-mini", "gemini-3.6-flash", "gpt-4o", "o1"]


def test_model_sort_key_tiers():
    from strand.ui.bridge import _model_sort_key

    ids = ["claude-opus-4", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-pro", "deepseek-r1:7b", "pinned-x"]
    assert sorted(ids, key=lambda m: _model_sort_key(m, "pinned-x")) == [
        "pinned-x", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-pro", "deepseek-r1:7b", "claude-opus-4",
    ]


def test_probe_models_ollama_tags(qapp):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={"models": [{"name": "llama3:8b"}, {"name": "nomic-embed-text"}, {"model": "qwen3"}]})

    b, _ = _run_probe(handler, "http://127.0.0.1:11434", "", "ollama")
    assert seen == ["http://127.0.0.1:11434/api/tags"]
    assert b.availableModels == ["qwen3", "llama3:8b"]
    assert b.probeStatus == "success"


def test_probe_models_failures_are_silent(qapp):
    def timeout(request):
        raise httpx.ConnectTimeout("slow")

    def refuse(request):
        raise httpx.ConnectError("no")

    for handler in (timeout, refuse, lambda r: httpx.Response(500), lambda r: httpx.Response(200, text="not json")):
        b, _ = _run_probe(handler, "http://h/v1")
        assert b.probeStatus == "failed" and b.availableModels == [] and b.isProbingModels is False
    b, _ = _run_probe(lambda r: httpx.Response(200, json={}), "not-a-url")
    assert b.probeStatus == "failed"


def test_engine_updates_presets_and_endpoint_override():
    from strand.config import engine_updates

    assert engine_updates("openrouter", "k", "m")["upstream_url"] == "https://openrouter.ai/api/v1"
    assert engine_updates("xai", "k", "m")["upstream_url"] == "https://api.x.ai/v1"
    assert engine_updates("openrouter", "k", "m", "https://proxy/v1")["upstream_url"] == "https://proxy/v1"
    assert engine_updates("custom", "k", "m", "http://h/v1")["upstream_url"] == "http://h/v1"


def _run_extractor_probe(handler, url="http://127.0.0.1:11434/v1"):
    import time

    factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))  # noqa: E731
    b = Bridge(config=Config(), model="m", probe_factory=factory)
    b.probeExtractorModels(url)
    assert b.extractorProbeStatus == "probing"
    deadline = time.time() + 5
    while b.extractorProbeStatus == "probing" and time.time() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    b.shutdown()
    return b


def test_probe_extractor_models_parses_tags_and_sorts_small_first(qapp):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        names = ["mistral-large", "qwen2.5:14b", "llama3.2:3b", "phi3:mini", "gemma2:27b"]
        return httpx.Response(200, json={"models": [{"name": n} for n in names]})

    b = _run_extractor_probe(handler, "http://127.0.0.1:11434/v1/")
    assert seen == ["http://127.0.0.1:11434/api/tags"]
    assert b.availableExtractorModels == ["llama3.2:3b", "phi3:mini", "qwen2.5:14b", "gemma2:27b", "mistral-large"]
    assert b.extractorProbeStatus == "success"


def test_probe_extractor_models_offline_is_silent(qapp):
    def refuse(request):
        raise httpx.ConnectError("no")

    def timeout(request):
        raise httpx.ConnectTimeout("slow")

    for handler in (refuse, timeout, lambda r: httpx.Response(500), lambda r: httpx.Response(200, text="nope")):
        b = _run_extractor_probe(handler)
        assert b.extractorProbeStatus == "failed" and b.availableExtractorModels == []
    b = _run_extractor_probe(lambda r: httpx.Response(200, json={}), "not-a-url")
    assert b.extractorProbeStatus == "failed" and b.availableExtractorModels == []


def test_probe_extractor_models_falls_back_to_openai_models(qapp):
    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(404)
        return httpx.Response(200, json={"data": [{"id": "big"}, {"id": "tiny-3b"}]})

    b = _run_extractor_probe(handler, "http://h:1/v1")
    assert b.availableExtractorModels == ["tiny-3b", "big"]


def test_pattern_based_lightweight_selection():
    from strand.ui.bridge import _model_sort_key, pick_lightweight_model

    ids = ["big-pro", "vendor-9-flash", "vendor-9-flash-lite", "x-nano", "claude-haiku-z", "opus-q"]
    assert pick_lightweight_model(ids) == "vendor-9-flash-lite"
    assert pick_lightweight_model(["big-pro", "vendor-flash", "x-nano"]) == "vendor-flash"
    assert pick_lightweight_model(["big-pro", "x-NANO"]) == "x-NANO"
    assert pick_lightweight_model(["big-pro", "gemini-pro"]) == ""
    assert pick_lightweight_model([]) == ""
    assert sorted(ids, key=lambda m: _model_sort_key(m, ""))[0] == "vendor-9-flash-lite"
    assert sorted(ids, key=lambda m: _model_sort_key(m, ""))[-1] == "opus-q"


def test_pick_default_model_uses_last_probe(qapp):
    ids = ["gpt-4o", "some-flash", "some-flash-lite"]
    b, _ = _run_probe(lambda r: httpx.Response(200, json={"data": [{"id": i} for i in ids]}), "https://h/v1", "", "custom")
    assert b.pickDefaultModel() == "some-flash-lite"
    b, _ = _run_probe(lambda r: httpx.Response(500), "https://h/v1")
    assert b.pickDefaultModel() == ""


def _seed_stance(db_file, rows):
    import sqlite3

    from strand.schema import SCHEMA_SQL

    conn = sqlite3.connect(db_file)
    conn.executescript(SCHEMA_SQL)
    op = conn.execute("INSERT INTO entities (name, archetype) VALUES ('Operator', 'person')").lastrowid
    for i, row in enumerate(rows):
        name, archetype, weight = row[:3]
        origin = row[3] if len(row) > 3 else "user_explicit"
        summary = row[4] if len(row) > 4 else ""
        tid = conn.execute(
            "INSERT INTO entities (name, archetype, summary) VALUES (?, ?, ?)", (name, archetype, summary)
        ).lastrowid
        conn.execute(
            "INSERT INTO edges (source_id, target_id, relation, weight, origin, updated_at) "
            "VALUES (?, ?, 'prefers', ?, ?, ?)",
            (op, tid, weight, origin, f"2026-01-01 00:00:{i:02d}"),
        )
    conn.commit()
    conn.close()


def test_active_stance_reads_memory_and_settings_card_is_read_only(qapp, home):
    from PySide6.QtCore import QMetaObject

    db_file = home / "memory.db"
    b = make_bridge(lambda r: httpx.Response(200, json={}), config=Config(db_path=str(db_file), upstream_api_key="k"))
    assert b.activeStanceNodes == []  # no database yet
    engine, win = _load_window(b)
    assert win.findChild(object, "personaEdit") is None
    assert win.findChild(object, "saveStance") is None
    QMetaObject.invokeMethod(win, "openSettings")
    assert win.findChild(object, "stancePlaceholder").property("visible") is True
    assert win.findChild(object, "stanceFooter") is None
    _seed_stance(
        db_file,
        [
            ("Concise diffs", "directive", 1.0),
            ("Dry wit", "trait", 0.8),
            ("Tabs", "preference", 0.5),
            ("Retired rule", "directive", 0.0),  # deprecated: excluded
            ("BMW", "vehicle", 1.0),  # not a stance archetype
        ],
    )
    QMetaObject.invokeMethod(win, "openSettings")
    assert b.activeStanceNodes == [
        {"label": "Tabs", "summary": "Tabs", "kind": "explicit"},
        {"label": "Dry wit", "summary": "Dry wit", "kind": "explicit"},
        {"label": "Concise diffs", "summary": "Concise diffs", "kind": "explicit"},
    ]
    assert win.findChild(object, "stancePlaceholder").property("visible") is False
    assert win.findChild(object, "stanceFooter") is None
    assert not hasattr(b, "activeStanceCount")


def test_active_stance_recency_cap_and_provenance(qapp, home):
    db_file = home / "memory.db"
    b = make_bridge(lambda r: httpx.Response(200, json={}), config=Config(db_path=str(db_file), upstream_api_key="k"))
    rows = [(f"Rule {i}", "directive", 1.0) for i in range(10)]
    rows.append(("Inferred", "trait", 0.7, "model_inferred", "Prefers terse answers"))
    rows.append(("Newest", "preference", 1.0, "user_explicit", "Use tabs"))
    _seed_stance(db_file, rows)
    b.refreshActiveStance()
    nodes = b.activeStanceNodes
    assert len(nodes) == 10
    assert nodes[0] == {"label": "Newest", "summary": "Use tabs", "kind": "explicit"}
    assert nodes[1] == {"label": "Inferred", "summary": "Prefers terse answers", "kind": "derived"}
    assert [n["label"] for n in nodes[2:]] == [f"Rule {i}" for i in range(9, 1, -1)]


def test_signal_handlers_quit_app_and_restore(qapp):
    import signal

    from strand.ui import app as app_mod

    class FakeApp:
        quits = 0

        def quit(self):
            self.quits += 1

    before = signal.getsignal(signal.SIGTERM)
    fake = FakeApp()
    handle = app_mod.install_signal_handlers(fake)
    try:
        assert signal.getsignal(signal.SIGTERM) is not before
        os.kill(os.getpid(), signal.SIGTERM)
        assert _wait(lambda: (QCoreApplication.processEvents() or True) and fake.quits == 1)
    finally:
        handle.restore()
    assert signal.getsignal(signal.SIGTERM) is before


def test_single_instance_collision_wakes_primary(qapp):
    from strand.ui import app as app_mod

    name = f"strand-test-{os.getpid()}"
    primary = app_mod.SingleInstance(name)
    woken = []
    assert primary.acquire() is True
    primary.on_activate = lambda: woken.append(1)
    import threading

    result = []
    t = threading.Thread(target=lambda: result.append(app_mod.notify_existing_instance(name, 2000)))
    t.start()
    assert _wait(lambda: (QCoreApplication.processEvents() or True) and bool(woken))
    t.join(5)
    assert result == [True]
    second = app_mod.SingleInstance(name)
    result.clear()
    t = threading.Thread(target=lambda: result.append(second.acquire()))
    t.start()
    assert _wait(lambda: (QCoreApplication.processEvents() or True) and not t.is_alive())
    t.join(5)
    assert result == [False]
    primary.close()
    assert app_mod.notify_existing_instance(name, 50) is False


# ---- Ring-1 mutation & rollback pills ----


def test_revert_backup_dispatches_and_reports_result(qapp):
    seen = []

    def handler(request):
        seen.append((request.url.path, json.loads(request.content)))
        ok = json.loads(request.content)["backup_id"] == "good_id"
        return httpx.Response(200, json={"path": "/x"}) if ok else httpx.Response(409, json={"error": {}})

    b = make_bridge(handler)
    reverted = []
    b.backupReverted.connect(reverted.append)
    assert b.revertBackup("") is False
    assert b.revertBackup("bad_id") is False
    assert b.revertedBackups == [] and reverted == []
    assert b.revertBackup("good_id") is True
    assert seen[-1] == ("/v1/backups/restore", {"backup_id": "good_id"})
    assert b.revertedBackups == ["good_id"] and reverted == ["good_id"]
    n = len(seen)
    assert b.revertBackup("good_id") is True  # idempotent: no second restore request
    assert len(seen) == n

    broken = make_bridge(lambda r: (_ for _ in ()).throw(httpx.ConnectError("down")))
    assert broken.revertBackup("good_id") is False


def test_mutation_header_recorded_on_turn(qapp):
    records = [{"path": "/p/a.txt", "op": "created", "backup_id": "b1"}]
    header = json.dumps(records)
    handler = lambda r: httpx.Response(  # noqa: E731
        200, content=sse("ok"), headers={bridge_mod.MUTATIONS_HEADER_NAME: header}
    )
    b = make_bridge(handler)
    emitted = []
    b.mutationsRecorded.connect(emitted.append)
    asyncio.run(b._stream([{"role": "user", "content": "hi"}]))
    assert json.loads(emitted[0]) == records
    assert b.diagnostics["mutations"] == records
    assert bridge_mod.parse_mutations('[{"path": 1}, {"path": "p", "op": "bogus", "backup_id": "b"}]') == []
    assert bridge_mod.parse_mutations("not json") == [] and bridge_mod.parse_mutations(None) == []


def test_qml_turn_model_exposes_mutations(qapp):
    from PySide6.QtCore import QMetaObject, Q_ARG, Qt

    b = make_bridge(lambda r: httpx.Response(200, json={}))
    engine, win = _load_window(b)
    win.setWidth(900)
    win.setHeight(640)
    win.show()
    payload = json.dumps([
        {"path": "/p/a.txt", "op": "created", "backup_id": "b1"},
        {"path": "/p/b.txt", "op": "removed", "backup_id": "b2"},
    ])
    assert len(b.mutationRecords(payload)) == 2 and b.mutationRecords("garbage") == []
    QMetaObject.invokeMethod(win, "note", Qt.ConnectionType.DirectConnection, Q_ARG("QVariant", "n"))
    b.mutationsRecorded.emit(payload)  # last row is a note: ignored, no crash
    QCoreApplication.processEvents()
    b.backupReverted.emit("b1")
    QCoreApplication.processEvents()
    win.hide()


def test_proxy_mutation_record_and_restore_endpoint(tmp_path, monkeypatch):
    from strand.tools import workspace

    monkeypatch.setattr(workspace.Path, "home", classmethod(lambda cls: tmp_path))
    root = tmp_path / "ws"
    root.mkdir()
    target = root / "a.txt"
    res = workspace.write_file(str(target), "one", [root])
    rec = workspace.mutation_record("write_file", res)
    assert rec == {"path": str(target.resolve()), "op": "created", "backup_id": res["backup"]}
    res2 = workspace.write_file(str(target), "two", [root])
    assert workspace.mutation_record("write_file", res2)["op"] == "modified"
    assert workspace.mutation_record("read_file", res2) is None
    assert workspace.mutation_record("write_file", {"error": "x"}) is None
    assert workspace.restore_backup(res2["backup"], [root])["deleted"] is False
    assert target.read_text() == "one"


def _roots_bridge(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    cfg = Config(workspace_roots=[str(root)])
    return make_bridge(lambda r: httpx.Response(200, content=b""), config=cfg), root


def test_inspect_dropped_text_file(qapp, tmp_path):
    b, root = _roots_bridge(tmp_path)
    f = root / "my notes.txt"
    f.write_text("x" * 4000)
    info = b.inspectDroppedFile(f.as_uri())
    assert info == {
        "safe": True,
        "path": str(f.resolve()),
        "name": "my notes.txt",
        "tokens": 1000,
        "is_image": False,
        "size_bytes": 4000,
    }


def test_inspect_dropped_tiny_and_large_text_caps(qapp, tmp_path):
    b, root = _roots_bridge(tmp_path)
    tiny = root / "t.md"
    tiny.write_text("")
    assert b.inspectDroppedFile(str(tiny))["tokens"] == 1
    big = root / "big.txt"
    big.write_bytes(b"a" * (512 * 1024))
    info = b.inspectDroppedFile(big.as_uri())
    assert info["tokens"] == 256 * 1024 // 4
    assert info["size_bytes"] == 512 * 1024


def test_inspect_dropped_image(qapp, tmp_path):
    b, root = _roots_bridge(tmp_path)
    img = root / "shot.PNG"
    img.write_bytes(b"\x89PNG" + b"0" * 100)
    info = b.inspectDroppedFile(img.as_uri())
    assert info["safe"] is True
    assert info["is_image"] is True
    assert info["tokens"] == 1600


def test_inspect_dropped_outside_workspace(qapp, tmp_path):
    b, root = _roots_bridge(tmp_path)
    outside = tmp_path / "plain.txt"
    outside.write_text("nope")
    b2 = make_bridge(lambda r: httpx.Response(200, content=b""), config=Config(workspace_roots=[]))
    info = b2.inspectDroppedFile(outside.as_uri())
    assert info == {"safe": False, "error": "outside_workspace", "path": str(outside.resolve())}


def test_inspect_dropped_symlink_escape_and_directory(qapp, tmp_path):
    b, root = _roots_bridge(tmp_path)
    outside = tmp_path / "o.txt"
    outside.write_text("nope")
    link = root / "link.txt"
    link.symlink_to(outside)
    info = b.inspectDroppedFile(link.as_uri())  # resolved target is outside: staged, never the link
    assert info["safe"] is True and Path(info["path"]).parent == root.resolve() / ".strand_staging"
    assert b.inspectDroppedFile(root.as_uri())["safe"] is False


def test_send_message_prepends_attachment_context(qapp, tmp_path):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, content=b"data: [DONE]\n\n")

    root = tmp_path / "ws"
    root.mkdir()
    f = root / "a.py"
    f.write_text("print(1)")
    out = tmp_path / "out.txt"
    out.write_text("x")
    b = make_bridge(handler, config=Config(workspace_roots=[str(root)]))
    pre = b._attachment_preamble([f.as_uri(), out.as_uri()])
    assert str(f.resolve()) in pre and "read_file" in pre
    assert str(out.resolve()) not in pre
    assert b._attachment_preamble([]) == ""


def test_send_message_retains_attachment_metadata_without_bytes(qapp, tmp_path):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, content=b"data: [DONE]\n\n")

    root = tmp_path / "ws"
    root.mkdir()
    doc = root / "a.py"
    doc.write_text("SECRET_BODY = 1")
    img = root / "shot.png"
    img.write_bytes(b"\x89PNG" + b"RAWBYTES" * 10)
    outside = tmp_path / "out.txt"
    outside.write_text("x")
    b = make_bridge(handler, config=Config(workspace_roots=[str(root)]))
    b._start_turn(
        "hi", attachments=b._attachment_meta([doc.as_uri(), img.as_uri(), outside.as_uri()])
    )
    entry = b.history[0]
    assert entry["content"] == "hi"
    assert entry["attachments"][:2] == [
        {"name": "a.py", "path": str(doc.resolve()), "is_image": False, "tokens": 3},
        {"name": "shot.png", "path": str(img.resolve()), "is_image": True, "tokens": 1600},
    ]
    staged = entry["attachments"][2]  # the out-of-workspace pick is staged inside the root
    assert staged["name"].endswith("_out.txt") and not staged["is_image"]
    assert Path(staged["path"]).parent == root.resolve() / ".strand_staging"
    dumped = json.dumps(b.history)
    assert "SECRET_BODY" not in dumped and "RAWBYTES" not in dumped
    for _ in range(100):
        if seen:
            break
        time.sleep(0.05)
    assert seen and all(set(m) == {"role", "content"} for m in seen[0]["messages"])
    b.newConversation()
    assert b.history == []


def test_send_message_slot_records_attachments(qapp, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    f = root / "n.md"
    f.write_text("abcd" * 10)
    b = make_bridge(
        lambda r: httpx.Response(200, content=b"data: [DONE]\n\n"),
        config=Config(workspace_roots=[str(root)]),
    )
    b.sendMessage("look", [f.as_uri()])
    assert b.history[0]["attachments"][0]["name"] == "n.md"
    assert b.history[0]["content"].endswith("look")
    b.newConversation()
    assert b.history == []


def test_paste_clipboard_image_stages_0600_png_in_workspace(qapp, tmp_path):
    from PySide6.QtGui import QColor, QGuiApplication, QImage

    b, root = _roots_bridge(tmp_path)
    image = QImage(8, 6, QImage.Format_RGB32)
    image.fill(QColor("#38bdf8"))
    QGuiApplication.clipboard().setImage(image)
    info = b.pasteClipboardImage()
    assert info["has_image"] is True and info["safe"] is True and info["is_image"] is True
    assert info["tokens"] == 1600 and info["name"].startswith("paste_") and info["name"].endswith(".png")
    staged = Path(info["path"])
    assert staged.parent == root.resolve() / ".strand_staging"
    assert staged.read_bytes().startswith(b"\x89PNG")
    assert stat.S_IMODE(staged.stat().st_mode) == 0o600
    assert stat.S_IMODE(staged.parent.stat().st_mode) == 0o700
    assert QImage(str(staged)).size() == image.size()


def test_paste_clipboard_text_only_falls_back(qapp, tmp_path):
    from PySide6.QtGui import QGuiApplication

    b, root = _roots_bridge(tmp_path)
    QGuiApplication.clipboard().setText("just text")
    assert b.pasteClipboardImage() == {"has_image": False}
    assert not (root / ".strand_staging").exists()


def test_paste_clipboard_image_without_workspace_root(qapp):
    from PySide6.QtGui import QColor, QGuiApplication, QImage

    b = make_bridge(lambda r: httpx.Response(200, content=b""), config=Config(workspace_roots=[]))
    image = QImage(4, 4, QImage.Format_RGB32)
    image.fill(QColor("red"))
    QGuiApplication.clipboard().setImage(image)
    info = b.pasteClipboardImage()
    assert info["has_image"] is True and info["safe"] is False
    assert b.primaryRootUrl() == ""


def test_primary_root_url(qapp, tmp_path):
    b, root = _roots_bridge(tmp_path)
    assert b.primaryRootUrl() == root.resolve().as_uri()


def test_qml_window_drop_area_and_attach_controls(qapp, home):
    b = make_bridge(lambda r: httpx.Response(200, json={}))
    engine, win = _load_window(b)
    area = win.findChild(object, "windowDropArea")
    assert area is not None and area.property("z") < 90
    assert area.property("width") == win.property("width")
    assert win.findChild(object, "dropIndicator").property("visible") is False
    assert win.findChild(object, "attachButton") is not None
    assert win.findChild(object, "attachDialog") is not None
    win.setProperty("settingsOpen", True)
    assert area.property("enabled") is False


# -- 4-step setup wizard ---------------------------------------------------------------
def test_qml_wizard_steps_and_copy(qapp, home):
    b = make_bridge(lambda r: httpx.Response(200, json={}))
    engine, win = _load_window(b)
    assert win.property("wizardStep") == 1
    assert win.findChild(object, "wizardPlate1").property("visible") is True
    assert win.findChild(object, "wizardPlate2").property("visible") is False
    assert win.findChild(object, "wizardLogo") is not None
    assert win.findChild(object, "welcomeCard").property("width") <= 680
    from PySide6.QtCore import QMetaObject, Qt

    QMetaObject.invokeMethod(win, "wizardNext", Qt.DirectConnection)
    assert win.property("wizardStep") == 2
    # Engine step blocks Next without an API key.
    QMetaObject.invokeMethod(win, "wizardNext", Qt.DirectConnection)
    assert win.property("wizardStep") == 2 and win.property("welcomeError")
    win.findChild(object, "welcomeKeyEdit").setProperty("text", "k" * 24)
    QMetaObject.invokeMethod(win, "wizardNext", Qt.DirectConnection)
    QMetaObject.invokeMethod(win, "wizardNext", Qt.DirectConnection)
    assert win.property("wizardStep") == 4
    assert win.property("wizardRoots") == ["~/Projects"]
    assert win.findChild(object, "wizardFinish").property("visible") is True
    QMetaObject.invokeMethod(win, "wizardBack", Qt.DirectConnection)
    assert win.property("wizardStep") == 3


def test_complete_setup_writes_everything(qapp, home, monkeypatch):
    import asyncio
    import stat

    from strand.db import DatabaseManager

    monkeypatch.setattr(bridge_mod, "get_host_context", lambda: {"user": "alice", "hostname": "workstation-01", "os": "Linux"})
    b = make_bridge(lambda r: httpx.Response(200, json={}))
    result = b.completeSetup({
        "provider": "gemini", "api_key": "AIza-test", "model": "gemini-3.6-flash", "endpoint_url": "",
        "operator": "Alice", "telemetry": True, "roots": ["~/Projects", "~/Work Dir", "~/Projects"],
    })
    assert result["ok"] is True
    assert result["ready"] == "Systems ready, Alice. Anchored to workstation-01 with ~/Projects and ~/Work Dir in view. What are we getting into?"
    path = home / ".config" / "strand" / "config.json"
    data = json.loads(path.read_text())
    assert data["operator_name"] == "Alice" and data["enable_host_telemetry"] is True
    assert data["workspace_roots"] == ["~/Projects", "~/Work Dir"]
    assert data["upstream_api_key"] == "AIza-test"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    dropin = home / ".config" / "systemd" / "user" / "strand.service.d" / "override.conf"
    text = dropin.read_text()
    assert "[Service]" in text and f'"-{home}/Work Dir"' in text and f"-{home}/Projects" in text
    assert b.operatorName == "Alice" and b.isConfigured is True

    async def edge():
        async with DatabaseManager(home / ".config" / "strand" / "memory.db") as db:
            async with db.conn.execute(
                "SELECT s.name, t.name, e.origin, e.confidence FROM edges e "
                "JOIN entities s ON s.id = e.source_id JOIN entities t ON t.id = e.target_id "
                "WHERE e.relation = 'operates_host'"
            ) as cur:
                return await cur.fetchall()

    assert [tuple(r) for r in asyncio.run(edge())] == [("Alice", "workstation-01", "user_explicit", 1.0)]


def test_complete_setup_validation_leaves_config_untouched(qapp, home):
    b = make_bridge(lambda r: httpx.Response(200, json={}))
    base = {"provider": "gemini", "api_key": "k", "model": "m", "operator": "Alice", "roots": ["~/Projects"]}
    assert b.completeSetup({**base, "api_key": " "})["step"] == 2
    assert b.completeSetup({**base, "roots": []})["step"] == 4
    assert not (home / ".config" / "strand" / "config.json").exists()
    assert not (home / ".config" / "systemd").exists()


def test_split_blocks_emits_typed_dicts():
    from strand.ui.bridge import split_blocks

    text = "Intro.\n\n```python\nx = 1\n```\n\n```diff\n--- a/f.py\n+++ b/f.py\n@@ -1 +1 @@\n-a\n+b\n```\n\nDone."
    blocks = split_blocks(text)
    assert [b["type"] for b in blocks] == ["prose", "code", "diff", "prose"]
    assert (blocks[1]["lang"], blocks[1]["text"]) == ("python", "x = 1")
    assert blocks[2]["text"].startswith("--- a/f.py")
    assert blocks[0]["text"] == "Intro."
    # Unlabelled fences holding a unified diff are still diffs.
    bare = split_blocks("```\n--- a/g\n+++ b/g\n@@ -1 +1 @@\n-a\n+b\n```")
    assert [b["type"] for b in bare] == ["diff"]


def test_bridge_copy_to_clipboard(qapp):
    from PySide6.QtGui import QGuiApplication

    b = make_bridge(lambda r: httpx.Response(200, json={}))
    b.copyToClipboard("hello")
    assert QGuiApplication.clipboard().text() == "hello"


def test_artifact_plate_instantiates_offscreen(qapp):
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine

    from strand.ui.app import MAIN_QML

    engine = _track_qml(QQmlEngine())
    engine.addImportPath(str(MAIN_QML.parent))
    comp = QQmlComponent(engine, QUrl.fromLocalFile(str(MAIN_QML.parent / "ArtifactPlate.qml")))
    plate = comp.create()
    assert plate is not None, comp.errorString()
    plate.setProperty("plateType", "diff")
    plate.setProperty("text", "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b")
    assert plate.property("badge") == "x.py"
    plate.setProperty("plateType", "code")
    plate.setProperty("lang", "python")
    assert plate.property("badge") == "python"
    plate.deleteLater()


def test_out_of_workspace_drop_is_staged_0600_and_cleaned(qapp, tmp_path):
    b, root = _roots_bridge(tmp_path)
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    img = downloads / "photo.png"
    img.write_bytes(b"\x89PNG" + b"1" * 50)
    info = b.inspectDroppedFile(img.as_uri())
    assert info["safe"] is True and info["is_image"] is True and info["name"].endswith("_photo.png")
    staged = Path(info["path"])
    assert staged.parent == root.resolve() / ".strand_staging"
    assert staged.read_bytes() == img.read_bytes()
    assert stat.S_IMODE(staged.stat().st_mode) == 0o600
    assert stat.S_IMODE(staged.parent.stat().st_mode) == 0o700
    assert bridge_mod.is_safe_path(staged, [root.resolve()])[0]
    again = b.inspectDroppedFile(str(staged))  # already in the workspace: used directly
    assert again["path"] == str(staged)
    b.newConversation()
    assert not staged.exists()


def test_out_of_workspace_drop_cleaned_on_shutdown(qapp, tmp_path):
    b, root = _roots_bridge(tmp_path)
    doc = tmp_path / "notes.txt"
    doc.write_text("hello")
    staged = Path(b.inspectDroppedFile(doc.as_uri())["path"])
    assert staged.exists()
    b.shutdown()
    assert not staged.exists()
    assert not (root / ".strand_staging").exists()


def test_denied_files_never_staged(qapp, tmp_path):
    b, root = _roots_bridge(tmp_path)
    outside = tmp_path / "Downloads"
    outside.mkdir()
    for name in (".env", ".env.local", "id_rsa", "server.key"):
        for base in (outside, root):
            f = base / name
            f.write_text("secret")
            info = b.inspectDroppedFile(f.as_uri())
            assert info["safe"] is False and info["error"] == "denied_file"
    assert not (root / ".strand_staging").exists()


def test_out_of_workspace_drop_size_limit_and_non_file(qapp, tmp_path, monkeypatch):
    b, root = _roots_bridge(tmp_path)
    monkeypatch.setattr(bridge_mod, "MAX_STAGE_BYTES", 10)
    big = tmp_path / "big.bin"
    big.write_bytes(b"x" * 11)
    assert b.inspectDroppedFile(big.as_uri())["error"] == "too_large"
    assert b.inspectDroppedFile(tmp_path.as_uri())["error"] == "not_a_file"
    assert not (root / ".strand_staging").exists()


def test_attachment_preamble_lists_only_non_images(qapp, tmp_path):
    b, root = _roots_bridge(tmp_path)
    a = root / "a.py"
    a.write_text("1")
    c = root / "c.png"
    c.write_bytes(b"\x89PNG")
    pre = b._attachment_preamble([a.as_uri(), c.as_uri()])
    assert str(a.resolve()) in pre and "read_file" in pre
    assert str(c.resolve()) not in pre and "read_image" not in pre and "parallel" not in pre
    assert b._attachment_preamble([c.as_uri()]) == ""


_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32



def _noise_png(path, w=3000, h=2000):
    from PySide6.QtGui import QImage

    raw = os.urandom(w * h)
    img = QImage(raw, w, h, w, QImage.Format.Format_Grayscale8).copy()
    assert img.save(str(path), "PNG")
    return path


def test_send_message_multiple_large_images_stay_under_budget(qapp, tmp_path):
    seen = []

    def handler(request):
        seen.append(request.content)
        return httpx.Response(200, content=b"data: [DONE]\n\n")

    root = tmp_path / "ws"
    root.mkdir()
    imgs = [_noise_png(root / f"big{i}.png") for i in range(3)]
    small = root / "small.png"
    small.write_bytes(_PNG)
    b = make_bridge(handler, config=Config(workspace_roots=[str(root)]))
    b.sendMessage("compare", [p.as_uri() for p in imgs] + [small.as_uri()])
    for _ in range(100):
        if seen:
            break
        time.sleep(0.05)
    assert seen
    assert len(seen[0]) < 6 * 1024 * 1024 < 10485760
    content = json.loads(seen[0])["messages"][-1]["content"]
    urls = [p["image_url"]["url"] for p in content[1:]]
    assert len(urls) == 4 and urls[-1].startswith("data:image/png;base64,")
    assert all(u.startswith("data:image/jpeg;base64,") for u in urls[:3])


def test_send_message_images_are_inline_multimodal_parts(qapp, tmp_path):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, content=b"data: [DONE]\n\n")

    root = tmp_path / "ws"
    root.mkdir()
    doc = root / "a.py"
    doc.write_text("x = 1")
    imgs = []
    for name in ("one.png", "two.png"):
        f = root / name
        f.write_bytes(_PNG)
        imgs.append(f)
    fake = root / "fake.png"
    fake.write_bytes(b"not an image")
    b = make_bridge(handler, config=Config(workspace_roots=[str(root)]))
    b.sendMessage("compare", [doc.as_uri(), imgs[0].as_uri(), imgs[1].as_uri(), fake.as_uri()])
    for _ in range(100):
        if seen:
            break
        time.sleep(0.05)
    assert seen
    content = seen[0]["messages"][-1]["content"]
    assert isinstance(content, list) and content[0]["type"] == "text"
    assert content[0]["text"].endswith("compare") and str(doc.resolve()) in content[0]["text"]
    assert str(imgs[0].resolve()) not in content[0]["text"]
    urls = [p["image_url"]["url"] for p in content[1:] if p["type"] == "image_url"]
    assert len(urls) == 2 and all(u.startswith("data:image/png;base64,") for u in urls)
    assert len(content) == 3  # text + 2 images; fake.png (bad magic bytes) is dropped, not sent
    entry = b.history[0]
    assert isinstance(entry["content"], str) and "base64" not in json.dumps(b.history)
    assert [a["name"] for a in entry["attachments"]][:1] == ["a.py"]


def test_compact_history_evicts_user_image_url_parts():
    from strand.session import SessionLedger

    uri = "data:image/png;base64," + "QUJD" * 100
    user1 = {
        "role": "user",
        "content": [
            {"type": "text", "text": "look"},
            {"type": "image_url", "image_url": {"url": uri}},
        ],
    }
    msgs = [user1, {"role": "assistant", "content": "ok"}, {"role": "user", "content": "next"}]
    out = SessionLedger.compact_history(msgs)
    assert "base64" not in json.dumps(out)
    assert out[0]["content"][0] == {"type": "text", "text": "look"}
    assert out[0]["content"][1]["type"] == "text" and "[Image:" in out[0]["content"][1]["text"]
    assert SessionLedger.compact_history(msgs[:1])[0] is user1  # latest user turn keeps the media


def test_empty_turn_notice_is_upstream_accurate():
    qml = (Path(__file__).parent.parent / "src/strand/ui/qml/main.qml").read_text()
    assert "No response returned by upstream model." in qml
    assert "tool iteration limits" not in qml


# -- Curated themes, operator fonts and persona-coupled styling ---------------------------
def test_appearance_config_defaults_and_persistence(qapp, home):
    from strand.config import Config, UI_THEMES, load_config, save_config_value

    assert UI_THEMES == ("obsidian", "graphite", "daylight")
    cfg = Config()
    assert cfg.ui_theme == "obsidian" and not hasattr(cfg, "persona_stance")
    assert not hasattr(cfg, "user_font")
    assert Config.from_env({}, {"ui_theme": "bogus"}).ui_theme == "obsidian"
    assert Config.from_env({}, {"ui_theme": "carbon"}).ui_theme == "obsidian"
    # A legacy user_font key in config.json is ignored without failing.
    legacy = Config.from_env({}, {"ui_theme": "Daylight", "user_font": "jetbrains"})
    assert legacy.ui_theme == "daylight" and not hasattr(legacy, "user_font")
    save_config_value("ui_theme", "Daylight")
    with pytest.raises(ValueError):
        save_config_value("ui_theme", "carbon")
    with pytest.raises(KeyError):
        save_config_value("user_font", "inter")
    assert load_config().ui_theme == "daylight"

    b = make_bridge(lambda r: httpx.Response(200, json={}))
    got = b.getConfig()
    assert "user_font" not in got and "persona_stance" not in got
    assert b.saveConfig({"ui_theme": "graphite"}) is True
    path = home / ".config" / "strand" / "config.json"
    data = json.loads(path.read_text())
    assert data["ui_theme"] == "graphite"
    got = b.getConfig()
    assert got["ui_theme"] == "graphite"
    assert b.saveConfig({"ui_theme": "bogus"}) is False
    assert b.saveConfig({"persona_stance": "peer_workbench"}) is True
    assert "persona_stance" not in json.loads(path.read_text())
    assert b.saveConfig({"ui_theme": "carbon"}) is False
    # The removed user_font key is an unknown key: ignored, never written.
    assert b.saveConfig({"user_font": "inter"}) is True
    assert json.loads(path.read_text()) == data


def test_bundled_fonts_packaged():
    root = Path(__file__).parent.parent
    fonts = root / "src/strand/ui/qml/fonts"
    for name in ("Inter", "IBMPlexSans", "JetBrainsMono"):
        assert (fonts / f"{name}.ttf").stat().st_size > 10_000
    assert not (fonts / "SourceSerif4.ttf").exists()
    assert "source serif" not in (fonts / "LICENSES.txt").read_text().lower()
    assert "SIL OPEN FONT LICENSE" in (fonts / "LICENSES.txt").read_text().upper()
    pyproject = (root / "pyproject.toml").read_text()
    assert "qml/fonts/*.ttf" in pyproject and "qml/fonts/*.txt" in pyproject


def test_qml_theme_token_switching(qapp, home):
    from PySide6.QtCore import Q_ARG, QMetaObject

    b = make_bridge(lambda r: httpx.Response(200, json={}))
    engine, win = _load_window(b)
    assert win.property("assistantFamily") and win.property("userFamily")
    canvas = {"obsidian": "#090b0e", "graphite": "#111317", "daylight": "#f4f6f8"}
    bubbles = {"obsidian": "#11161d", "graphite": "#161a20", "daylight": "#ffffff"}
    users = {"obsidian": "#141c2b", "graphite": "#1c212b", "daylight": "#e2e8f0"}
    fonts = {"obsidian": "Inter", "graphite": "JetBrains Mono", "daylight": "Inter"}
    QMetaObject.invokeMethod(win, "openSettings")
    # Theme lives in its own compact themeCard; ACTIVE STANCE is a read-only mirror; no appearance card.
    assert win.findChild(object, "appearancePanel") is None
    for name in ("fontInter", "fontJetbrains", "fontSystem", "themeCarbon"):
        assert win.findChild(object, name) is None
    assert win.findChild(object, "themeSelector") is not None
    for seg, theme_name in (("themeGraphite", "graphite"), ("themeDaylight", "daylight"), ("themeObsidian", "obsidian")):
        win.findChild(object, seg).click()
        assert win.property("color").name() == canvas[theme_name]
        assert win.property("assistantSurface").name() == bubbles[theme_name]
        assert win.property("userRecess").name() == users[theme_name]
        assert fonts[theme_name] in win.property("userFamily")
        assert fonts[theme_name] in win.property("uiFamily")
        assert "IBM Plex Sans" in win.property("assistantFamily")  # one assistant voice on every theme
        assert json.loads((home / ".config/strand/config.json").read_text())["ui_theme"] == theme_name
    # Daylight: dark ink on light surfaces (contrast), cool persona accents, no dark-only washes.
    win.findChild(object, "themeDaylight").click()
    assert win.property("textColor").name() == "#0f172a"
    assert win.property("textColor").lightness() < win.property("color").lightness()
    assert win.property("assistantText").name() == "#0f172a"
    assert win.property("dim").name() == "#475569"
    assert win.property("assistantBorder").red() == 2 and win.property("assistantBorder").blue() == 199
    for name in ("stanceSelector", "stancePeer", "stanceMentor", "stanceOperator", "stanceDropdown", "stanceDescription"):
        assert win.findChild(object, name) is None
    assert win.findChild(object, "stanceTitle").property("text") == "ACTIVE STANCE"
    assert win.findChild(object, "stanceFooter") is None
    # Ordering: decay pills, then whisper, then the THEME selector in its own card below.
    decay = win.findChild(object, "decayHorizon")
    horizon = win.findChild(object, "horizonWhisper")
    themes = win.findChild(object, "themeSelector")
    ys = [i.mapToItem(None, 0, 0).y() for i in (decay, horizon, themes)]
    assert ys[0] < ys[1] < ys[2]
    card = win.findChild(object, "themeCard")
    assert card is not None
    assert card.mapToItem(None, 0, 0).y() > horizon.mapToItem(None, 0, 0).y()
    assert horizon.property("text")
    win.findChild(object, "themeObsidian").click()
    assert win.property("textColor").name() == "#e6e9ed"


def _walk_items(item):
    for child in item.childItems():
        yield child
        yield from _walk_items(child)


def _pump(seconds):
    import time

    deadline = time.time() + seconds
    while time.time() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.01)


def test_qml_active_stance_renders_wrapping_pill_cloud(qapp, home):
    from PySide6.QtCore import QMetaObject

    db_file = home / "memory.db"
    b = make_bridge(lambda r: httpx.Response(200, json={}), config=Config(db_path=str(db_file), upstream_api_key="k"))
    rows = [("Old Rule", "directive", 1.0, "user_explicit", "A long explanatory sentence.")]
    rows += [(f"Trait {i}", "trait", 1.0, "model_inferred") for i in range(11)]
    _seed_stance(db_file, rows)
    engine, win = _load_window(b)
    win.setWidth(900)
    win.setHeight(640)
    win.show()
    QMetaObject.invokeMethod(win, "openSettings")
    _pump(0.2)
    assert win.findChild(object, "stanceTitle") is not None
    assert win.findChild(object, "stanceFooter") is None
    assert win.findChild(object, "stancePlaceholder").property("visible") is False
    labels = []

    def walk(item):
        for child in item.childItems():
            if child.objectName() == "stancePillLabel":
                labels.append(child)
            walk(child)

    flow = win.findChild(object, "stanceList")
    assert flow.property("clip") is True
    walk(flow)
    assert len(labels) == 10
    assert [(l.property("text"), l.property("color").name()) for l in labels] == [
        (f"Trait {i}", "#38bdf8") for i in range(10, 0, -1)
    ]
    assert len({round(l.mapToItem(flow, 0, 0).y()) for l in labels}) >= 1
    win.hide()


def test_qml_active_stance_explicit_pill_is_amber(qapp, home):
    from PySide6.QtCore import QMetaObject

    db_file = home / "memory.db"
    b = make_bridge(lambda r: httpx.Response(200, json={}), config=Config(db_path=str(db_file), upstream_api_key="k"))
    _seed_stance(db_file, [("Tabs", "preference", 1.0, "user_explicit", "Always use tabs.")])
    engine, win = _load_window(b)
    win.show()
    QMetaObject.invokeMethod(win, "openSettings")
    _pump(0.2)
    labels = []

    def walk(item):
        for child in item.childItems():
            if child.objectName() == "stancePillLabel":
                labels.append(child)
            walk(child)

    walk(win.findChild(object, "stanceList"))
    (label,) = labels
    assert (label.property("text"), label.property("color").name()) == ("Tabs", "#f59e0b")
    win.hide()


def _run_upstream_probe(handler, url, key="", config=None):
    factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))  # noqa: E731
    b = Bridge(config=config or Config(), model="m", probe_factory=factory)
    b.probeUpstreamModels(url, key) if key else b.probeUpstreamModels(url)
    assert b.upstreamProbeStatus == "probing" and b.isProbingUpstreamModels is True
    deadline = time.time() + 5
    while b.isProbingUpstreamModels and time.time() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    b.shutdown()
    return b


def test_probe_upstream_models_uses_stored_key_for_matching_url(qapp, home):
    from strand.config import save_config

    save_config({"upstream_url": "https://up.example/v1", "upstream_api_key": "stored-secret"})
    seen = []

    def handler(request):
        seen.append(request.headers.get("authorization"))
        return httpx.Response(200, json={"data": [{"id": "gpt-x"}, {"id": "text-embedding-3"}]})

    b = _run_upstream_probe(handler, "https://up.example/v1/")
    assert seen == ["Bearer stored-secret"]
    assert b.availableUpstreamModels == ["gpt-x"] and b.upstreamProbeStatus == "success"
    assert b.availableModels == [] and b.availableExtractorModels == []  # no collision
    seen.clear()
    _run_upstream_probe(handler, "https://other.example/v1")  # URL mismatch: stored key not sent
    assert seen == [None]


def test_probe_upstream_models_explicit_key_overrides_stored(qapp, home):
    from strand.config import save_config

    save_config({"upstream_url": "https://up.example/v1", "upstream_api_key": "stored-secret"})
    seen = []

    def handler(request):
        seen.append(request.headers.get("authorization"))
        return httpx.Response(200, json={"data": [{"id": "a"}]})

    _run_upstream_probe(handler, "https://up.example/v1", "typed-key")
    assert seen == ["Bearer typed-key"]


def test_probe_upstream_models_offline_is_silent(qapp, home):
    def refuse(request):
        raise httpx.ConnectError("no")

    for handler in (refuse, lambda r: httpx.Response(500), lambda r: httpx.Response(200, text="nope")):
        b = _run_upstream_probe(handler, "https://up.example/v1", "k")
        assert b.upstreamProbeStatus == "failed" and b.availableUpstreamModels == []
        assert b.isProbingUpstreamModels is False
    b = _run_upstream_probe(lambda r: httpx.Response(200, json={}), "not-a-url", "k")
    assert b.upstreamProbeStatus == "failed"


def test_qml_upstream_routing_order_and_model_dropdown(qapp, home):
    from strand.config import save_config

    save_config({"upstream_url": "https://up.example/v1", "upstream_api_key": "stored-secret"})
    handler = lambda r: httpx.Response(200, json={"data": [{"id": "m-one"}, {"id": "m-two"}]})  # noqa: E731
    b = Bridge(
        config=Config(upstream_api_key="k"),
        model="m",
        probe_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    from PySide6.QtCore import QMetaObject

    engine, win = _load_window(b)
    win.setWidth(900)
    win.setHeight(700)
    win.show()
    QMetaObject.invokeMethod(win, "openSettings")
    _pump(0.2)
    url = win.findChild(object, "upstreamUrlEdit")
    key = win.findChild(object, "apiKeyEdit")
    model = win.findChild(object, "upstreamModelBox")
    status = win.findChild(object, "upstreamModelsStatus")
    assert model is not None and status is not None
    assert _wait(lambda: status.property("visible") is True)
    _pump(0.1)
    assert model.property("editable") is True
    assert win.findChild(object, "modelEdit") is None
    ys = [i.mapToItem(None, 0, 0).y() for i in (url, key, model, status)]
    assert ys[0] < ys[1] < ys[2] < ys[3]


def test_active_stance_hides_faded_inferred_nodes_under_permanent(qapp, home):
    import sqlite3

    db_file = home / "memory.db"
    rows = [
        ("Stale Trait", "trait", 1.0, "model_inferred", "stale"),
        ("Stale Pref", "preference", 1.0, "model_inferred", "stale"),
        ("Fresh Trait", "trait", 1.0, "model_inferred", "fresh"),
        ("Old Rule", "directive", 1.0, "user_explicit", "old"),
        ("Touched Trait", "trait", 1.0, "model_inferred", "touched"),
    ]
    _seed_stance(db_file, rows)
    conn = sqlite3.connect(db_file)
    conn.execute("UPDATE entities SET origin = 'model_inferred', confidence = 0.6 WHERE name LIKE '%Trait' OR name = 'Stale Pref'")
    conn.execute("UPDATE entities SET created_at = datetime('now', '-200 days') WHERE name IN ('Stale Trait', 'Stale Pref', 'Old Rule', 'Touched Trait')")
    conn.execute("UPDATE entities SET last_accessed_at = datetime('now', '-1 days') WHERE name = 'Touched Trait'")
    conn.commit()
    conn.close()
    b = make_bridge(
        lambda r: httpx.Response(200, json={}),
        config=Config(db_path=str(db_file), upstream_api_key="k", decay_enabled=False),
    )
    b.refreshActiveStance()
    labels = {n["label"] for n in b.activeStanceNodes}
    assert labels == {"Fresh Trait", "Old Rule", "Touched Trait"}


def test_qml_lock_button_and_unlocked_banner_follow_private_mode(qapp):
    from PySide6.QtCore import QMetaObject

    b = make_bridge(lambda r: httpx.Response(200, content=sse("ok")))
    engine, win = _load_window(b)
    lock = win.findChild(object, "lockButton")
    glyph = win.findChild(object, "lockGlyph")
    banner = win.findChild(object, "privateBanner")
    text = win.findChild(object, "privateBannerText")
    link = win.findChild(object, "bannerLockButton")
    assert None not in (lock, glyph, banner, text, link)

    # Protected (default): closed emerald padlock, no banner.
    assert not b.privateMode
    assert lock.property("active") is False
    assert lock.property("tip") == "Private items protected (Click to unlock for this session)"
    assert glyph.property("opacity") == pytest.approx(0.75)
    assert banner.property("visible") is False

    # Unlocked: open amber padlock plus the slim session strip.
    assert b.runCommand("/private on") and b.privateMode
    assert lock.property("active") is True
    assert lock.property("tip") == "Private items unlocked (Click to lock)"
    assert glyph.property("opacity") == pytest.approx(1.0)
    assert banner.property("visible") is True
    from strand.ui.app import MAIN_QML

    qml = Path(MAIN_QML).read_text()
    strip = qml[qml.index("id: privateBanner"):qml.index("id: list")]
    assert "Layout.preferredHeight: 26" in strip  # slim strip; layout is not polished offscreen
    assert banner.property("color").name() == "#f59e0b"
    assert banner.property("color").alphaF() == pytest.approx(0.10, abs=0.01)
    assert text.property("text") == (
        "Private memory unlocked for this session \u2014 private nodes may be sent upstream"
    )
    assert text.property("font").pixelSize() == 11

    # The inline Lock action runs /private off and the strip disappears again.
    QMetaObject.invokeMethod(link, "clicked")
    assert not b.privateMode
    assert lock.property("active") is False
    assert banner.property("visible") is False


def test_save_config_model_default_syncs_live_model(qapp, home, monkeypatch):
    monkeypatch.delenv("STRAND_UI_MODEL", raising=False)
    factory = lambda: httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    b = Bridge(config=Config(model_default="old-model"), client_factory=factory)
    assert b.modelName == "old-model"
    seen = []
    b.modelChanged.connect(lambda: seen.append(b.modelName))
    assert b.saveConfig({"model_default": "models/gemini-3.6-flash"}) is True
    assert b.modelName == "models/gemini-3.6-flash"
    assert seen == ["models/gemini-3.6-flash"]
    assert b.saveConfig({"model_default": "models/gemini-3.6-flash"}) is True  # unchanged: no emit
    assert b.saveConfig({"persona_prompt": "x"}) is True
    assert len(seen) == 1

    pinned = Bridge(config=Config(model_default="old-model"), model="pinned", client_factory=factory)
    got = []
    pinned.modelChanged.connect(lambda: got.append(1))
    assert pinned.saveConfig({"model_default": "models/other"}) is True
    assert pinned.modelName == "pinned" and got == []

    monkeypatch.setenv("STRAND_UI_MODEL", "env-model")
    env_b = Bridge(config=Config(), client_factory=factory)
    assert env_b.saveConfig({"model_default": "models/other"}) is True
    assert env_b.modelName == "env-model"


def test_diagnostics_cognitive_fields_defaults_and_turn(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("ok"), headers={"X-Strand-Grounding": "entities=2;edges=1"}))
    d = b.diagnostics
    assert d["grounding_summary"] == "None yet" and d["ledger_turns"] == 0
    assert d["graph_summary"] == "Unavailable" and d["extractor_summary"] == "Not configured"
    b._history.append({"role": "user", "content": "hi"})
    asyncio.run(b._stream([{"role": "user", "content": "hi"}]))
    d = b.diagnostics
    assert d["ledger_turns"] == 1 and d["ledger"] == "Active"
    assert d["grounding_summary"] != "None yet"
    b.newConversation()
    d = b.diagnostics
    assert d["grounding_summary"] == "None yet" and d["ledger_turns"] == 0
    for key in ("ttft_ms", "total_ms", "throughput", "token_count", "ledger", "transport", "sessionId", "model",
                "status", "private", "promptChars", "replyChars", "latencyMs", "firstTokenMs", "outcome"):
        assert key in d


def _settle_telemetry(b, timeout=5.0):
    import time

    from PySide6.QtCore import QCoreApplication

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        if b.diagnostics["graph_summary"] != "Unavailable":
            return
        time.sleep(0.005)
    raise AssertionError("telemetry refresh did not finish in time")


def _telemetry_bridge(stats_status, extractor_ok, model="qwen2.5:14b"):
    def handler(request):
        if request.url.path == "/v1/memory/stats":
            if stats_status != 200:
                return httpx.Response(stats_status, json={})
            return httpx.Response(200, json={"entities": 5, "edges": 7, "episodes": 3})
        return httpx.Response(200, json={})

    factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://strand")  # noqa: E731
    probe = lambda: httpx.AsyncClient(  # noqa: E731
        transport=httpx.MockTransport(lambda r: httpx.Response(200 if extractor_ok else 503, json={}))
    )
    cfg = Config(extractor_model=model, extractor_url="http://127.0.0.1:11434/v1", upstream_api_key="k")
    return Bridge(config=cfg, model="m", client_factory=factory, probe_factory=probe)


def test_refresh_telemetry_reports_graph_and_extractor(qapp):
    b = _telemetry_bridge(200, True)
    asyncio.run(b._refresh_telemetry())
    d = b.diagnostics
    assert d["graph_summary"] == "5 entities \u00b7 7 edges \u00b7 3 episodes"
    assert d["extractor_summary"] == "qwen2.5:14b (Reachable)"


def test_refresh_telemetry_offline_states(qapp):
    b = _telemetry_bridge(500, False)
    asyncio.run(b._refresh_telemetry())
    assert b.diagnostics["graph_summary"] == "Unavailable" and b.diagnostics["extractor_summary"] == "Offline"
    b = _telemetry_bridge(200, True, model="")
    asyncio.run(b._refresh_telemetry())
    assert b.diagnostics["extractor_summary"] == "Not configured"


def test_refresh_telemetry_slot_runs_off_thread_and_emits(qapp):
    b = _telemetry_bridge(200, True)
    changed = []
    b.diagnosticsChanged.connect(lambda: changed.append(1))
    b.refreshTelemetry()
    _settle_telemetry(b)
    assert changed and b.diagnostics["graph_summary"].startswith("5 entities")
    b.shutdown()


def test_qml_telemetry_tab_selection(qapp, home):
    from PySide6.QtCore import Q_ARG, QMetaObject

    b = _telemetry_bridge(200, True)
    engine, win = _load_window(b)
    QMetaObject.invokeMethod(win, "openSettings")
    QMetaObject.invokeMethod(win, "selectSettingsTab", Q_ARG("QVariant", 2))
    assert win.property("settingsTab") == 2
    _settle_telemetry(b)
    assert b.diagnostics["graph_summary"].startswith("5 entities")
    host = win.findChild(object, "telemetryTabHost")
    assert host is not None and host.property("visible") is True
    assert host.property("diag")["graph_summary"].startswith("5 entities")  # tab is bound to the live map
    QMetaObject.invokeMethod(win, "toggleTelemetry")  # already on tab 2: closes
    assert win.property("settingsOpen") is False
    QMetaObject.invokeMethod(win, "toggleTelemetry")  # closed: opens straight on Telemetry
    assert win.property("settingsOpen") is True and win.property("settingsTab") == 2
    b.shutdown()


# ---- slash-command registry & autocomplete popover (OBS-UI-020) ------------------------------
def test_command_registry_drives_help_and_dispatch(qapp):
    from strand.ui.bridge import COMMANDS, HELP_TEXT

    b = make_bridge(lambda r: httpx.Response(200, content=sse("ok")))
    entries = b.property("commands")
    assert [e["name"] for e in entries] == [c["name"] for c in COMMANDS]
    assert {"new", "private", "model", "help"} <= {e["name"] for e in entries}
    assert "onboard" not in {e["name"] for e in entries}
    for e in entries:
        assert set(e) == {"name", "syntax", "summary", "takesArg"}
        assert e["syntax"].startswith("/" + e["name"])
        assert e["syntax"] in HELP_TEXT and e["summary"] in HELP_TEXT
        assert not b.runCommand("/" + e["name"]).startswith("Unknown command")
    assert set(b._command_handlers()) == {c["name"] for c in COMMANDS}
    entries.clear()  # a copy: the registry itself is untouched
    assert len(b.property("commands")) == len(COMMANDS)


def test_qml_command_popover_filter_and_selection(qapp):
    from PySide6.QtCore import Q_ARG, QMetaObject

    requests = []
    b = make_bridge(lambda r: requests.append(r) or httpx.Response(200, content=sse("ok")))
    engine, win = _load_window(b)
    input_item = win.findChild(object, "messageInput")
    popover = win.findChild(object, "commandPopover")
    assert input_item is not None and popover is not None

    def names():
        return [m["name"] for m in win.property("commandMatches").toVariant()]

    assert not popover.property("visible")
    input_item.setProperty("text", "/")
    assert names() == [c["name"] for c in b.property("commands")] and popover.property("visible")
    input_item.setProperty("text", "/M")
    assert names() == ["model"]
    input_item.setProperty("text", "/zzz")
    assert names() == [] and not popover.property("visible")
    input_item.setProperty("text", "/model x")  # whitespace: argument typing, no popover
    assert names() == [] and not popover.property("visible")
    input_item.setProperty("text", "hello /n")
    assert names() == []

    # Down moves the selection; Tab/Enter on an argument command inserts `/cmd `.
    input_item.setProperty("text", "/")
    assert win.property("commandIndex") == 0
    QMetaObject.invokeMethod(win, "moveCommand", Q_ARG("QVariant", 1))
    assert win.property("commandIndex") == 1
    QMetaObject.invokeMethod(win, "moveCommand", Q_ARG("QVariant", -1))
    QMetaObject.invokeMethod(win, "moveCommand", Q_ARG("QVariant", -1))
    assert win.property("commandIndex") == len(names()) - 1  # wraps
    input_item.setProperty("text", "/pri")
    QMetaObject.invokeMethod(win, "acceptCommand", Q_ARG("QVariant", True))
    assert input_item.property("text") == "/private "
    assert not popover.property("visible")

    # Enter on a zero-arg command executes immediately and never reaches the transport.
    b.setPrivateMode(True)
    input_item.setProperty("text", "/ne")
    QMetaObject.invokeMethod(win, "acceptCommand", Q_ARG("QVariant", True))
    assert input_item.property("text") == "" and requests == []

    # Esc dismisses the popover first, keeping the typed text; typing re-arms it.
    input_item.setProperty("text", "/he")
    assert popover.property("visible")
    QMetaObject.invokeMethod(win, "handleEscape")
    assert not popover.property("visible") and input_item.property("text") == "/he"
    input_item.setProperty("text", "/hel")
    assert popover.property("visible")
    QMetaObject.invokeMethod(win, "handleEscape")
    QMetaObject.invokeMethod(win, "handleEscape")  # second Esc clears the input
    assert input_item.property("text") == ""


# -- OBS-UI-019: tiered session history, continuity recall and New chat chrome ---------------------


def _send_and_wait(b, text):
    b.sendMessage(text)
    assert _wait(lambda: not b.busy and b.buffered == 0 and b.history and b.history[-1]["role"] == "assistant")
    QCoreApplication.processEvents()


def test_session_ring_buffer_evicts_oldest_and_secures_modes(tmp_path):
    from strand.ui.sessions import SessionStore

    store = SessionStore(tmp_path / "data" / "strand" / "ui_sessions", cap=3)
    for i in range(5):
        assert store.save(f"ui-s{i}", [{"role": "user", "content": f"topic {i}"}], now=1000.0 + i)
    names = sorted(p.stem for p in store.root.glob("*.json"))
    assert names == ["ui-s2", "ui-s3", "ui-s4"]  # ui-s0/ui-s1 unlinked automatically
    assert [r["sessionId"] for r in store.list(now=2000.0)] == ["ui-s4", "ui-s3", "ui-s2"]
    assert stat.S_IMODE(store.root.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in store.root.glob("*.json"))
    assert store.load("ui-s4") == [{"role": "user", "content": "topic 4"}]
    assert store.load("../escape") is None and not store.save("../escape", [{"role": "user", "content": "x"}])


def test_session_store_strips_base64_and_private_turns():
    from strand.ui.sessions import visible_messages

    blob = "data:image/png;base64," + "A" * 200
    history = [
        {"role": "user", "content": f"look {blob}"},
        {"role": "assistant", "content": "seen"},
        {"role": "user", "content": "secret", "private": True},
        {"role": "assistant", "content": "hidden", "private": True},
    ]
    out = visible_messages(history)
    assert out == [{"role": "user", "content": "look [image omitted]"}, {"role": "assistant", "content": "seen"}]


def test_bridge_persists_public_turns_but_never_private_ones(qapp):
    b = make_bridge(lambda r: httpx.Response(200, content=sse("ok")))
    _send_and_wait(b, "public question")
    sid = b.sessionId
    path = b._session_store.root / f"{sid}.json"
    assert path.is_file() and stat.S_IMODE(path.stat().st_mode) == 0o600
    b.runCommand("/private on")
    _send_and_wait(b, "classified question")
    saved = json.loads(path.read_text())
    contents = [m["content"] for m in saved["messages"]]
    assert contents == ["public question", "ok"]
    assert "classified" not in path.read_text()
    # A session that only ever held private turns leaves no file at all.
    b.newConversation()
    _send_and_wait(b, "only private")
    assert not (b._session_store.root / f"{b.sessionId}.json").exists()
    b.refreshSessions()
    assert [s["sessionId"] for s in b.hotSessions] == [sid]


def test_hot_session_reopen_rebinds_session_id_and_history(qapp):
    seen = []
    b = make_bridge(lambda r: seen.append(r) or httpx.Response(200, content=sse("ok")))
    _send_and_wait(b, "alpha thread")
    first = b.sessionId
    b.newConversation()
    assert b.sessionId != first
    restored = []
    b.sessionRestored.connect(restored.append)
    assert b.openSession(first, "hot") is True
    assert b.sessionId == first and len(b.history) == 2
    payload = json.loads(restored[0])
    assert payload["card"] == {} and payload["messages"][0]["content"] == "alpha thread"
    assert b.openSession("ui-missing", "hot") is False


def _seed_graph(db_path):
    from strand.db import DatabaseManager

    async def go():
        async with DatabaseManager(db_path) as db:
            a = await db.upsert_entity("Atlas", "project", "Migration project")
            c = await db.upsert_entity("Postgres", "system", "Database")
            p = await db.upsert_entity("Vault", "private", "Hidden")
            await db.upsert_edge(a, c, "runs_on")
            await db.upsert_edge(a, p, "guards")
            await db.record_episode("old-public", "Operator planned the Atlas migration onto Postgres.", [a, c])
            await db.record_episode("old-public", "Atlas cutover rehearsed.", [a])
            await db.record_episode("old-private", "Vault rotation discussed.", [a, p])
            await db.record_episode("ui-hot", "Already hot.", [a])

    asyncio.run(go())


def test_cold_session_opens_with_continuity_card_and_continues(qapp, tmp_path):
    db_path = tmp_path / "graph" / "memory.db"
    _seed_graph(db_path)
    seen = []
    b = make_bridge(lambda r: seen.append(r) or httpx.Response(200, content=sse("ok")), config=Config(db_path=db_path))
    b._session_store.save("ui-hot", [{"role": "user", "content": "hot"}])
    b.refreshSessions()
    older = {s["sessionId"]: s for s in b.olderSessions}
    assert set(older) == {"old-public"}  # private-linked episode hidden, hot session not duplicated
    assert older["old-public"]["tier"] == "cold" and older["old-public"]["episodes"] == 2
    assert older["old-public"]["title"].startswith("Operator planned the Atlas")
    assert older["old-public"]["date"] and "age" in older["old-public"]
    restored = []
    b.sessionRestored.connect(restored.append)
    assert b.openSession("old-private", "cold") is False  # fail-closed: no card for private episodes
    assert b.openSession("old-public", "cold") is True
    card = json.loads(restored[0])["card"]
    assert "Atlas migration" in card["narrative"] and card["episodes"] == 2
    assert {e["name"] for e in card["entities"]} == {"Atlas", "Postgres"}  # private entity never a chip
    assert [e["text"] for e in card["edges"]] == ["Atlas \u2014runs_on\u2192 Postgres"]
    assert b.sessionId == "old-public" and b.history == []
    _send_and_wait(b, "continue please")
    assert seen[-1].headers["X-Session-Id"] == "old-public"
    assert json.loads(seen[-1].content)["session_id"] == "old-public"


def test_memory_db_gets_no_ui_session_blobs(qapp, tmp_path):
    import sqlite3

    db_path = tmp_path / "graph" / "memory.db"
    _seed_graph(db_path)
    def count():
        conn = sqlite3.connect(db_path)
        try:
            return conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
        finally:
            conn.close()

    before = count()
    b = make_bridge(lambda r: httpx.Response(200, content=sse("ok")), config=Config(db_path=db_path))
    _send_and_wait(b, "no blobs here")
    b.refreshSessions()
    b.openSession("old-public", "cold")
    assert count() == before


def test_qml_session_drawer_new_chat_and_continuity_card(qapp, tmp_path):
    from PySide6.QtCore import QMetaObject

    db_path = tmp_path / "graph" / "memory.db"
    _seed_graph(db_path)
    b = make_bridge(lambda r: httpx.Response(200, content=sse("ok")), config=Config(db_path=db_path, upstream_api_key="k"))
    engine, win = _load_window(b)
    assert win.property("sessionsOpen") is False
    assert win.findChild(object, "newChatButton") is not None and win.findChild(object, "drawerToggle") is not None
    QMetaObject.invokeMethod(win, "toggleSessions")  # drawer button / Ctrl+H
    assert win.property("sessionsOpen") is True
    assert [s["sessionId"] for s in b.olderSessions] == ["ui-hot", "old-public"]
    assert win.findChild(object, "olderToggle") is not None
    # Opening a cold session pins the card and rebinds the session id.
    assert b.openSession("old-public", "cold")
    QCoreApplication.processEvents()
    card = win.property("continuityCard").toVariant()
    assert card and card["sessionId"] == "old-public"
    assert win.findChild(object, "continuityCard") is not None
    assert b.sessionId == "old-public"
    # The header New chat button routes to the same path as /new and Ctrl+L.
    button = win.findChild(object, "newChatButton")
    QMetaObject.invokeMethod(button, "clicked")
    QCoreApplication.processEvents()
    assert b.sessionId != "old-public" and win.property("continuityCard") is None
    QMetaObject.invokeMethod(win, "toggleSessions")
    assert win.property("sessionsOpen") is False
    b.shutdown()
