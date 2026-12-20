"""Launcher for the unified Strand desktop/tray app (`strand`, alias `strand-workbench`, `python -m strand.ui`)."""

from __future__ import annotations

import sys
from pathlib import Path

QML_DIR = Path(__file__).parent / "qml"
MAIN_QML = QML_DIR / "main.qml"


SETTINGS_ORG = "strand"
SETTINGS_APP = "strand"
GEOMETRY_KEY = "window/geometry"
WIDTH_KEY = "window/width"
HEIGHT_KEY = "window/height"
MIN_WIDTH = 540
MIN_HEIGHT = 640
DEFAULT_WIDTH = 780
DEFAULT_HEIGHT = 1020
SAVE_DELAY_MS = 300
LOCAL_SCHEMES = ("file", "qrc", "data")


def fallback_icon_path() -> str:
    """First existing strand.svg: repo `packaging/icons` (source/editable) or the user hicolor dir."""
    candidates = (
        Path(__file__).resolve().parents[3] / "packaging" / "icons" / "strand.svg",
        Path.home() / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps" / "strand.svg",
    )
    for path in candidates:
        if path.is_file():
            return str(path)
    return str(candidates[0])


def make_settings():
    """QSettings store for UI state (window geometry); native format under the user's config dir."""
    from PySide6.QtCore import QSettings

    return QSettings(SETTINGS_ORG, SETTINGS_APP)


def restore_geometry(window, settings) -> bool:
    """Apply saved `x, y, width, height` to a QQuickWindow; False if absent or invalid."""
    raw = settings.value(GEOMETRY_KEY)
    try:
        x, y, width, height = (int(v) for v in raw)
    except (TypeError, ValueError):
        return False
    if width < max(window.minimumWidth(), 1) or height < max(window.minimumHeight(), 1):
        return False
    screen = window.screen()
    if screen is not None and not screen.availableGeometry().intersects(_rect(x, y, width, height)):
        return False  # saved on a monitor that is no longer attached
    window.setGeometry(x, y, width, height)
    return True


def save_size(window, settings) -> None:
    """Persist width/height (the only geometry a Wayland compositor lets clients own)."""
    settings.setValue(WIDTH_KEY, int(window.width()))
    settings.setValue(HEIGHT_KEY, int(window.height()))
    settings.sync()


def restore_size(window, settings) -> bool:
    """Apply saved width/height clamped to MIN_WIDTH/MIN_HEIGHT; False if absent or invalid."""
    try:
        width = int(settings.value(WIDTH_KEY))
        height = int(settings.value(HEIGHT_KEY))
    except (TypeError, ValueError):
        window.setWidth(DEFAULT_WIDTH)
        window.setHeight(DEFAULT_HEIGHT)
        return False
    window.setWidth(max(width, MIN_WIDTH))
    window.setHeight(max(height, MIN_HEIGHT))
    return True


def save_geometry(window, settings) -> None:
    save_size(window, settings)
    settings.setValue(GEOMETRY_KEY, [window.x(), window.y(), window.width(), window.height()])
    settings.sync()


def restore_window(window, settings, platform: str = "") -> None:
    """Restore size everywhere; restore (x, y) only where the platform allows it.

    Wayland compositors ignore client positioning, so position is skipped there, and any
    failure while positioning is swallowed.
    """
    if platform.lower() != "wayland":
        try:
            restore_geometry(window, settings)
        except Exception:  # noqa: BLE001 - positioning is best effort
            pass
    try:
        restore_size(window, settings)
    except Exception:  # noqa: BLE001
        pass


def _rect(x: int, y: int, width: int, height: int):
    from PySide6.QtCore import QRect

    return QRect(x, y, width, height)


def install_egress_guard(engine) -> object:
    """Make the QML engine's network access manager refuse every non-local request (SEC-NET-007).

    Defense in depth behind `bridge.neutralize_images`: only `file`, `qrc` and `data` URLs load.
    Returns the factory; the caller must keep it alive as long as the engine.
    """
    from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest
    from PySide6.QtQml import QQmlNetworkAccessManagerFactory

    class _LocalOnlyManager(QNetworkAccessManager):
        def createRequest(self, op, request, outgoing_data=None):  # noqa: N802 - Qt override
            if request.url().scheme().lower() not in LOCAL_SCHEMES:
                request = QNetworkRequest(request)
                request.setUrl("strand-blocked:")
            return super().createRequest(op, request, outgoing_data)

    class _Factory(QQmlNetworkAccessManagerFactory):
        def create(self, parent):
            return _LocalOnlyManager(parent)

    factory = _Factory()
    engine.setNetworkAccessManagerFactory(factory)
    return factory


def ensure_stdio() -> None:
    """Give detached launches (`Terminal=false`) usable stdout/stderr.

    Desktop launchers may start the process with closed standard streams, leaving
    `sys.stdout`/`sys.stderr` as None; any later print or Qt message would then raise or
    block. Missing streams become a devnull sink; live streams are left untouched.
    """
    import os

    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115


WAKE_TIMEOUT_MS = 500
TRIGGER_LINGER_MS = 1500  # keep the one-shot process alive long enough for the toast to show
TRIGGER_TIMEOUT_MS = 120_000
PULSE_FIRST_CHECK_MS = 10_000


def instance_name() -> str:
    """Per-user local-socket name (`strand-<uid>`) guarding against concurrent instances."""
    from strand.ui.tray import instance_name as _name

    return _name()


def notify_existing_instance(name: str, timeout_ms: int = WAKE_TIMEOUT_MS) -> bool:
    """Send `show` to a live primary instance; False if nobody is listening on `name`."""
    from strand.ui.tray import CMD_SHOW, send_command

    return send_command(name, CMD_SHOW, timeout_ms)


class SingleInstance:
    """Primary-instance guard: a QLocalServer that relays `show` messages to `on_activate`."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.server = None
        self.on_activate = None

    def acquire(self) -> bool:
        """True if this process is now the primary instance; False if another one answered."""
        from strand.ui.tray import InstanceServer

        if notify_existing_instance(self.name):
            return False
        server = InstanceServer(self.name, self._on_command)
        if not server.listen():
            return False
        self.server = server
        return True

    def _on_command(self, command: str) -> None:
        from strand.ui.tray import CMD_SHOW

        if command == CMD_SHOW and self.on_activate is not None:
            self.on_activate()

    def close(self) -> None:
        if self.server is not None:
            self.server.close()
            self.server = None


def install_signal_handlers(app):
    """Route SIGINT/SIGTERM to `app.quit()` without timers (wakeup fd + QSocketNotifier).

    Returns a handle with `.restore()`; keep it alive as long as the app runs.
    """
    import signal
    import socket

    from PySide6.QtCore import QSocketNotifier

    rsock, wsock = socket.socketpair()
    rsock.setblocking(False)
    wsock.setblocking(False)
    previous_fd = signal.set_wakeup_fd(wsock.fileno())
    sigs = (signal.SIGINT, signal.SIGTERM)
    previous = {s: signal.signal(s, lambda *_: None) for s in sigs}  # non-default handler -> fd write
    notifier = QSocketNotifier(rsock.fileno(), QSocketNotifier.Type.Read)

    def on_signal() -> None:
        try:
            rsock.recv(64)
        except OSError:
            pass
        app.quit()

    notifier.activated.connect(on_signal)

    class _Handle:
        def restore(self) -> None:
            notifier.setEnabled(False)
            signal.set_wakeup_fd(previous_fd)
            for s, h in previous.items():
                signal.signal(s, h)
            rsock.close()
            wsock.close()

    handle = _Handle()
    handle.notifier = notifier  # keep alive
    handle.trigger = on_signal
    return handle


def parse_args(argv):
    """Parse Strand's own flags; unknown (Qt) arguments are passed through untouched."""
    import argparse

    from strand.ui.tray import TRIGGERS

    parser = argparse.ArgumentParser(prog="strand", description="Strand desktop interface.")
    parser.add_argument("--minimized", "--tray", dest="minimized", action="store_true",
                        help="start hidden in the system tray (when a tray is available)")
    parser.add_argument("--trigger", choices=TRIGGERS, default=None,
                        help="run a splice once via the running instance (or standalone with a desktop alert)")
    return parser.parse_known_args(list(argv))


def run_standalone_trigger(app, splices, controller, tray) -> int:
    """No running instance: run `react` once in-process, toast only on signal, then exit."""
    from PySide6.QtCore import QTimer

    if not splices.available:
        print("strand: --trigger needs the strand-splice package", file=sys.stderr)
        return 1
    app.setQuitOnLastWindowClosed(False)
    if tray is not None:
        tray.show()
    splices.notificationRequested.connect(controller.show_message)
    finished = QTimer(app)  # app-owned: never a parentless timer that outlives this call
    finished.setSingleShot(True)
    finished.timeout.connect(app.quit)

    def on_busy_changed():
        return splices.idle and not finished.isActive() and finished.start(TRIGGER_LINGER_MS)

    splices.busyChanged.connect(on_busy_changed)
    deadline = QTimer(app)
    deadline.setSingleShot(True)
    deadline.timeout.connect(app.quit)
    deadline.start(TRIGGER_TIMEOUT_MS)
    splices.triggerReact()
    code = app.exec()
    try:
        splices.busyChanged.disconnect(on_busy_changed)
    except (RuntimeError, TypeError):  # already disconnected or the bridge is gone
        pass
    finished.stop()
    deadline.stop()
    finished.deleteLater()
    deadline.deleteLater()
    splices.shutdown()
    if tray is not None:
        tray.hide()
    return int(code)


def main(argv: list[str] | None = None) -> int:
    ensure_stdio()
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtGui import QIcon
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuickControls2 import QQuickStyle
    from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

    from strand.ui import tray as tray_mod
    from strand.ui.bridge import Bridge
    from strand.ui.splices_bridge import SplicesBridge

    full = list(sys.argv if argv is None else argv)
    args, qt_args = parse_args(full[1:])
    QQuickStyle.setStyle("Basic")  # fully custom-styled controls; no native-style overrides
    app = QApplication.instance() or QApplication(full[:1] + qt_args)
    app.setApplicationName("Strand")
    app.setDesktopFileName("strand")  # Wayland app_id -> strand.desktop
    icon = QIcon.fromTheme("strand", QIcon(fallback_icon_path()))
    app.setWindowIcon(icon)

    name = tray_mod.instance_name()
    command = tray_mod.trigger_command(args.trigger) if args.trigger else tray_mod.CMD_SHOW
    if tray_mod.send_command(name, command, WAKE_TIMEOUT_MS):
        return 0  # a running instance has been told what to do

    tray_available = bool(QSystemTrayIcon.isSystemTrayAvailable())
    tray = tray_mod.make_tray(icon)
    splices = SplicesBridge()

    if args.trigger:
        ctl = tray_mod.TrayController(app, None, None, splices, tray, tray_available=tray_available)
        return run_standalone_trigger(app, splices, ctl, tray)

    app.setQuitOnLastWindowClosed(True)  # replaced by TrayController.install when a tray exists
    bridge = Bridge()
    engine = QQmlApplicationEngine()
    egress_guard = install_egress_guard(engine)  # noqa: F841 - kept alive with the engine
    engine.rootContext().setContextProperty("bridge", bridge)
    engine.rootContext().setContextProperty("splicesBridge", splices)
    engine.load(QUrl.fromLocalFile(str(MAIN_QML)))
    if not engine.rootObjects():
        print("strand: failed to load main.qml", file=sys.stderr)
        return 1
    window = engine.rootObjects()[0]
    settings = make_settings()
    restore_window(window, settings, app.platformName())

    ctl = tray_mod.TrayController(
        app, window, bridge, splices, tray, tray_available=tray_available,
        activation_trigger=QSystemTrayIcon.ActivationReason.Trigger,
    )
    ctl.install(QMenu())
    tray_mod.install_close_guard(window, ctl)  # close hides to the tray while one is active
    server = tray_mod.InstanceServer(name, ctl.handle_command)
    if not server.listen():
        print("strand: could not open the single-instance socket", file=sys.stderr)
    if args.minimized and ctl.hide_on_close:
        window.hide()  # start in the tray; `show` or a tray click brings the window back

    def persist() -> None:
        try:
            save_geometry(window, settings)
        except Exception:  # noqa: BLE001 - never fail on shutdown or resize
            pass

    timer = QTimer(app)
    timer.setSingleShot(True)
    timer.setInterval(SAVE_DELAY_MS)
    timer.timeout.connect(persist)
    window.widthChanged.connect(timer.start)
    window.heightChanged.connect(timer.start)
    app.aboutToQuit.connect(persist)
    app.aboutToQuit.connect(bridge.shutdown)  # cancel and join every strand-ui-io worker
    app.aboutToQuit.connect(splices.shutdown)
    signal_handle = install_signal_handlers(app)  # noqa: F841 - kept alive for the app lifetime

    def on_closing() -> None:
        # Only reached when the close guard let the close through (no tray): quit for real.
        bridge.shutdown()
        splices.shutdown()
        app.quit()

    window.closing.connect(on_closing)

    splices.refreshSplices()
    if tray_available:
        splices.startPulseWatch()
        QTimer.singleShot(PULSE_FIRST_CHECK_MS, splices.checkPulse)
    bridge.checkConnection()
    code = app.exec()
    server.close()
    bridge.shutdown()  # idempotent; guarantees no worker thread outlives exec()
    splices.shutdown()
    if tray is not None:
        tray.hide()
    engine.deleteLater()
    return int(code)


if __name__ == "__main__":
    sys.exit(main())
