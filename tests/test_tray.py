"""Offline tests: TrayController, single-instance command relay and the `strand` CLI flags."""

import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import QCoreApplication  # noqa: E402

from strand.ui import app as app_mod  # noqa: E402
from strand.ui import tray as tray_mod  # noqa: E402
from strand.ui.tray import InstanceServer, TrayController, send_command  # noqa: E402


class FakeSignal:
    def __init__(self):
        self.slots = []

    def connect(self, fn):
        self.slots.append(fn)


class FakeTray:
    def __init__(self):
        self.activated = FakeSignal()
        self.menu = None
        self.shown = False
        self.messages = []

    def setContextMenu(self, menu):
        self.menu = menu

    def show(self):
        self.shown = True

    def showMessage(self, *args):
        self.messages.append(args)


class FakeMenu:
    def __init__(self):
        self.actions = {}
        self.separators = 0

    def addAction(self, text, cb):
        self.actions[text] = cb

    def addSeparator(self):
        self.separators += 1


class FakeWindow:
    def __init__(self, visible=True, active=True):
        self.visible, self.active = visible, active
        self.calls = []

    def isVisible(self):
        return self.visible

    def isActive(self):
        return self.active

    def hide(self):
        self.calls.append("hide")
        self.visible = self.active = False

    def showNormal(self):
        self.calls.append("show")
        self.visible = True

    def raise_(self):
        self.calls.append("raise")

    def requestActivate(self):
        self.calls.append("activate")
        self.active = True


class FakeApp:
    def __init__(self):
        self.quit_on_last = None
        self.quit_called = False

    def setQuitOnLastWindowClosed(self, value):
        self.quit_on_last = value

    def quit(self):
        self.quit_called = True


class FakeBridge:
    def __init__(self):
        self.calls = []

    def newConversation(self):
        self.calls.append("newConversation")

    def shutdown(self):
        self.calls.append("shutdown")


class FakeSplices:
    def __init__(self):
        self.calls = []
        self.notificationRequested = FakeSignal()

    def triggerReact(self):
        self.calls.append("triggerReact")

    def shutdown(self):
        self.calls.append("shutdown")


def make(available=True, window=None):
    app, bridge, splices = FakeApp(), FakeBridge(), FakeSplices()
    tray, menu = FakeTray(), FakeMenu()
    window = window or FakeWindow()
    ctl = TrayController(app, window, bridge, splices, tray, tray_available=available,
                         activation_trigger="T")
    ctl.install(menu)
    return ctl, app, bridge, splices, tray, menu, window


def _drain():
    """Deliver queued deleteLater() calls (closed relay sockets) before the next test runs a loop."""
    from PySide6.QtCore import QEvent

    for _ in range(3):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
        QCoreApplication.processEvents()


@pytest.fixture
def owned():
    """Fixture-owned Qt teardown (OBS-TEST-023): objects passed to `owned(obj)` are shut down,
    hidden and `deleteLater()`d on pass or fail, so none survives its test."""
    items = []

    def track(obj):
        items.append(obj)
        return obj

    yield track
    for obj in reversed(items):
        try:
            if hasattr(obj, "shutdown"):
                obj.shutdown()
            if hasattr(obj, "hide"):
                obj.hide()
            obj.deleteLater()
        except RuntimeError:  # C++ object already deleted
            pass
    items.clear()
    _drain()


def _wait(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return False


# ---- controller -------------------------------------------------------------------------------
def test_install_with_tray_gates_close_and_builds_menu():
    ctl, app, _, splices, tray, menu, _ = make(True)
    assert app.quit_on_last is False and ctl.hide_on_close is True
    assert list(menu.actions) == ["Open Strand", "New Session", "Quit"]
    assert menu.separators == 1
    assert tray.menu is menu and tray.shown and tray.activated.slots
    assert splices.notificationRequested.slots == [ctl.show_message]


def test_install_without_tray_quits_on_close():
    ctl, app, _, splices, tray, menu, _ = make(False)
    assert app.quit_on_last is True and ctl.hide_on_close is False
    assert menu.actions == {} and not tray.shown and splices.notificationRequested.slots == []
    ctl.show_message("t", "b", False)  # headless: silent no-op
    assert tray.messages == []


def test_left_click_toggles_window():
    ctl, _, _, _, _, _, win = make(True, FakeWindow(visible=True, active=True))
    ctl.on_activated("T")
    assert win.calls == ["hide"]
    ctl.on_activated("T")
    assert win.calls[1:] == ["show", "raise", "activate"]
    win.calls.clear()
    ctl.on_activated("other")  # right/middle click do not toggle
    assert win.calls == []
    win.visible, win.active = True, False  # visible but behind: raise it
    ctl.on_activated("T")
    assert win.calls == ["show", "raise", "activate"]


def test_menu_actions():
    ctl, app, bridge, splices, _, menu, win = make(True, FakeWindow(visible=False, active=False))
    menu.actions["Open Strand"]()
    assert win.calls == ["show", "raise", "activate"]
    win.calls.clear()
    menu.actions["New Session"]()
    assert bridge.calls == ["newConversation"] and "show" in win.calls
    menu.actions["Quit"]()
    assert bridge.calls[-1] == "shutdown" and splices.calls == ["shutdown"]
    assert app.quit_called and ctl.hide_on_close is False  # quitting must not be vetoed


def test_show_message_uses_tray_when_available():
    from PySide6.QtWidgets import QSystemTrayIcon

    ctl, _, _, _, tray, _, _ = make(True)
    ctl.show_message("Strand: React", "hello", False)
    ctl.show_message("Strand: Host alert", "boom", True)
    assert tray.messages[0][:3] == ("Strand: React", "hello", QSystemTrayIcon.MessageIcon.Information)
    assert tray.messages[1][2] == QSystemTrayIcon.MessageIcon.Warning


def test_handle_command_routes_ipc():
    ctl, _, _, splices, _, _, win = make(True, FakeWindow(visible=False, active=False))
    ctl.handle_command("show")
    assert "show" in win.calls
    ctl.handle_command("trigger:react")
    ctl.handle_command("trigger:bogus")
    ctl.handle_command("nonsense")
    assert splices.calls == ["triggerReact"]


def test_window_none_is_safe():
    ctl = TrayController(FakeApp(), None, FakeBridge(), FakeSplices(), tray_available=False)
    ctl.open_window()
    ctl.toggle_window()
    ctl.handle_command("show")


# ---- real Qt pieces ---------------------------------------------------------------------------
def test_make_tray_sets_tooltip(qapp, monkeypatch):
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QSystemTrayIcon

    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: False))
    assert tray_mod.make_tray(QIcon()) is None
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    tray = tray_mod.make_tray(QIcon())
    assert tray.toolTip() == "Strand — Working Memory Companion"


def test_packaged_icon_exists():
    path = app_mod.fallback_icon_path()
    assert os.path.isfile(path) and path.endswith("packaging/icons/strand.svg")


def test_close_guard_hides_only_with_tray(qapp, owned):
    from PySide6.QtGui import QCloseEvent
    from PySide6.QtQuick import QQuickWindow

    win = owned(QQuickWindow())
    win.show()
    ctl, *_ = make(True, win)
    owned(tray_mod.install_close_guard(win, ctl))  # _CloseGuard (child of win)
    event = QCloseEvent()
    qapp.sendEvent(win, event)
    assert event.isAccepted() is False and not win.isVisible()
    ctl.tray_available = False  # no tray: the close goes through
    event = QCloseEvent()
    qapp.sendEvent(win, event)
    assert event.isAccepted() is True


# ---- single-instance relay --------------------------------------------------------------------
def test_instance_name_is_per_user():
    assert tray_mod.instance_name() == f"strand-{os.getuid()}"
    assert app_mod.instance_name() == f"strand-{os.getuid()}"


def test_server_receives_show_and_trigger_commands(qapp):
    name = f"strand-test-{os.getpid()}"
    got = []
    server = InstanceServer(name, got.append)
    assert server.listen()
    try:
        results = []
        t = threading.Thread(target=lambda: results.extend([
            send_command(name, "show", 2000), send_command(name, "trigger:react", 2000)]))
        t.start()
        assert _wait(lambda: got == ["show", "trigger:react"])
        t.join(5)
        assert results == [True, True]
    finally:
        server.close()
        _drain()
    assert send_command(name, "show", timeout_ms=50) is False  # nobody listening any more


def test_single_instance_collision_wakes_primary(qapp):
    name = f"strand-test-si-{os.getpid()}"
    primary = app_mod.SingleInstance(name)
    woken = []
    try:
        assert primary.acquire() is True
        primary.on_activate = lambda: woken.append(1)
        result = []
        t = threading.Thread(target=lambda: result.append(app_mod.notify_existing_instance(name, 2000)))
        t.start()
        assert _wait(lambda: bool(woken))
        t.join(5)
        assert result == [True]
        second = app_mod.SingleInstance(name)
        result.clear()
        t = threading.Thread(target=lambda: result.append(second.acquire()))
        t.start()
        assert _wait(lambda: not t.is_alive())
        t.join(5)
        assert result == [False]
    finally:
        primary.close()  # a failed assertion must not leak the listening QLocalServer name
        _drain()
    assert app_mod.notify_existing_instance(name, 50) is False


# ---- CLI flags --------------------------------------------------------------------------------
def test_parse_args_flags():
    assert app_mod.parse_args([])[0].minimized is False
    assert app_mod.parse_args(["--minimized"])[0].minimized is True
    assert app_mod.parse_args(["--tray"])[0].minimized is True
    args, rest = app_mod.parse_args(["--trigger", "react", "-platform", "offscreen"])
    assert args.trigger == "react" and rest == ["-platform", "offscreen"]
    with pytest.raises(SystemExit):
        app_mod.parse_args(["--trigger", "bogus"])


def _record_sends(monkeypatch):
    sent = []
    monkeypatch.setattr(
        tray_mod, "send_command", lambda name, cmd, *a, **k: sent.append((name, cmd)) or True
    )
    return sent


def test_trigger_forwarded_to_running_instance(qapp, monkeypatch):
    sent = _record_sends(monkeypatch)
    assert app_mod.main(["strand", "--trigger", "react"]) == 0
    assert sent == [(tray_mod.instance_name(), "trigger:react")]


def test_plain_launch_forwards_show_to_running_instance(qapp, monkeypatch):
    sent = _record_sends(monkeypatch)
    assert app_mod.main(["strand"]) == 0
    assert sent == [(tray_mod.instance_name(), "show")]


def test_standalone_trigger_toasts_only_on_signal(qapp, monkeypatch, tmp_path, owned):
    """No running instance: one-shot react, toast iff signal, then a clean exit 0."""
    from PySide6.QtWidgets import QSystemTrayIcon

    from strand.ui import splices_bridge as sb
    from tests.test_splices_bridge import FakeOrch, outcome

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(tray_mod, "send_command", lambda *a, **k: False)
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    monkeypatch.setattr(app_mod, "TRIGGER_LINGER_MS", 10)
    monkeypatch.setattr(sb, "_orchestrator", lambda: FakeOrch())
    real_bridge = sb.SplicesBridge
    monkeypatch.setattr(sb, "SplicesBridge", lambda *a, **k: owned(real_bridge(*a, **k)))
    shown = []
    monkeypatch.setattr(QSystemTrayIcon, "showMessage", lambda self, *a: shown.append(a))

    FakeOrch.reset()
    FakeOrch.outcomes["react"] = outcome("react", "[NO_SIGNAL]", signal=False)
    assert app_mod.main(["strand", "--trigger", "react"]) == 0
    assert shown == []

    FakeOrch.outcomes["react"] = outcome("react", "nginx failed.", signal=True)
    assert app_mod.main(["strand", "--trigger", "react"]) == 0
    assert [s[:2] for s in shown] == [("Strand: React", "nginx failed.")]


def test_standalone_trigger_without_splice_exits_nonzero(qapp, monkeypatch, capsys, owned):
    from strand.ui import splices_bridge as sb

    monkeypatch.setattr(tray_mod, "send_command", lambda *a, **k: False)
    monkeypatch.setattr(sb, "load_core", lambda: None)
    real_bridge = sb.SplicesBridge
    monkeypatch.setattr(sb, "SplicesBridge", lambda *a, **k: owned(real_bridge(*a, **k)))
    assert app_mod.main(["strand", "--trigger", "react"]) == 1
    assert "strand-splice" in capsys.readouterr().err
