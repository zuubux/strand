"""System tray behaviour and the single-instance command relay of the `strand` desktop app.

`TrayController` is free of Qt imports (fake tray/window objects make it unit-testable); the
`QLocalServer` relay and the close guard import PySide6 lazily. A secondary `strand` invocation
forwards a command (`show`, `trigger:react`) over the per-user local socket `strand-<uid>` and exits.

Splice work goes through the `SplicesBridge` handed to the controller; this module itself never
needs `strand_splice`.
"""

from __future__ import annotations

import os
from typing import Any, Callable

INSTANCE_NAME_PREFIX = "strand"
CMD_SHOW = "show"
CMD_TRIGGER_PREFIX = "trigger:"
TRIGGER_REACT = "react"
TRIGGERS = (TRIGGER_REACT,)
CONNECT_TIMEOUT_MS = 500
TOAST_MS = 8000
TRAY_TOOLTIP = "Strand — Working Memory Companion"


def instance_name() -> str:
    """Per-user `QLocalServer` name (`strand-<uid>`)."""
    return f"{INSTANCE_NAME_PREFIX}-{os.getuid()}"


def trigger_command(name: str) -> str:
    return f"{CMD_TRIGGER_PREFIX}{name}"


# ---- single instance ----------------------------------------------------------------------------
def send_command(name: str, command: str, timeout_ms: int = CONNECT_TIMEOUT_MS) -> bool:
    """Send `command` to a running instance; False when none is listening."""
    from PySide6.QtNetwork import QLocalSocket

    sock = QLocalSocket()
    sock.connectToServer(name)
    if not sock.waitForConnected(timeout_ms):
        return False
    sock.write((command + "\n").encode("utf-8"))
    sock.waitForBytesWritten(timeout_ms)
    sock.disconnectFromServer()
    if sock.state() != QLocalSocket.LocalSocketState.UnconnectedState:
        sock.waitForDisconnected(timeout_ms)
    return True


class InstanceServer:
    """Owns the `QLocalServer`; each received line is passed to `on_command`."""

    def __init__(self, name: str, on_command: Callable[[str], None]) -> None:
        from PySide6.QtNetwork import QLocalServer

        self.name = name
        self._on_command = on_command
        self._server = QLocalServer()
        self._clients: list[Any] = []  # keep wrappers alive until the peer disconnects
        self._dying: dict[int, Any] = {}  # released sockets, referenced until Qt destroys them
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._accept)

    def listen(self) -> bool:
        from PySide6.QtNetwork import QLocalServer

        QLocalServer.removeServer(self.name)  # stale socket from a crashed instance
        return bool(self._server.listen(self.name))

    def close(self) -> None:
        self._server.close()
        for sock in list(self._clients):
            self._release(sock)

    def _accept(self) -> None:
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            if sock is None:
                return
            self._clients.append(sock)
            sock.readyRead.connect(lambda s=sock: self._read(s))
            sock.disconnected.connect(lambda s=sock: self._release(s))
            if sock.bytesAvailable():
                self._read(sock)

    def _release(self, sock: Any) -> None:
        if sock not in self._clients:
            return
        self._clients.remove(sock)
        # Detach from the QLocalServer so the wrapper owns the socket, then let Qt delete it on the
        # next loop turn while a reference keeps the wrapper alive until `destroyed` fires.
        sock.setParent(None)
        key = id(sock)
        self._dying[key] = sock
        sock.destroyed.connect(lambda *_a, k=key: self._dying.pop(k, None))
        sock.deleteLater()

    def _read(self, sock: Any) -> None:
        data = bytes(sock.readAll().data()).decode("utf-8", errors="replace")
        for line in data.splitlines():
            if line.strip():
                self._on_command(line.strip())


# ---- tray ---------------------------------------------------------------------------------------
class TrayController:
    """Tray behaviour, free of Qt imports so it is testable with fake tray/window objects.

    `bridge` is the main `Bridge` (needs `newConversation()` and `shutdown()`); `splices` is the
    `SplicesBridge` (needs `triggerReact()`, `shutdown()` and the `notificationRequested` signal).
    """

    def __init__(self, app: Any, window: Any, bridge: Any, splices: Any, tray: Any = None,
                 *, tray_available: bool = False, activation_trigger: Any = None) -> None:
        self.app = app
        self.window = window
        self.bridge = bridge
        self.splices = splices
        self.tray = tray
        self.tray_available = tray_available
        self.activation_trigger = activation_trigger
        self.quitting = False
        self.close_guard: Any = None

    @property
    def hide_on_close(self) -> bool:
        """Closing the window hides it to the tray (instead of quitting) while a tray is active."""
        return self.tray_available and self.tray is not None and not self.quitting

    def install(self, menu: Any) -> None:
        """Apply close-gating and wire the tray (menu needs `addAction(text, cb)`/`addSeparator()`)."""
        self.app.setQuitOnLastWindowClosed(not self.tray_available)
        if not self.tray_available or self.tray is None:
            return
        menu.addAction("Open Strand", self.open_window)
        menu.addAction("New Session", self.new_session)
        menu.addSeparator()
        menu.addAction("Quit", self.quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self.on_activated)
        self.tray.show()
        self.splices.notificationRequested.connect(self.show_message)

    # -- window ------------------------------------------------------------------------------
    def open_window(self) -> None:
        w = self.window
        if w is None:
            return
        w.showNormal()
        w.raise_()
        w.requestActivate()

    def toggle_window(self) -> None:
        w = self.window
        if w is None:
            return
        if w.isVisible() and w.isActive():
            w.hide()
        else:
            self.open_window()

    def on_activated(self, reason: Any) -> None:
        if self.activation_trigger is None or reason == self.activation_trigger:
            self.toggle_window()

    # -- menu actions ------------------------------------------------------------------------
    def new_session(self) -> None:
        self.bridge.newConversation()
        self.open_window()

    def quit(self) -> None:
        self.quitting = True
        self.splices.shutdown()
        self.bridge.shutdown()
        self.app.quit()

    # -- alerts ------------------------------------------------------------------------------
    def show_message(self, title: str, body: str, urgent: bool = False) -> None:
        """Desktop alert through the tray; a silent no-op when headless."""
        if not self.tray_available or self.tray is None:
            return
        from PySide6.QtWidgets import QSystemTrayIcon

        icon = (QSystemTrayIcon.MessageIcon.Warning if urgent
                else QSystemTrayIcon.MessageIcon.Information)
        self.tray.showMessage(title, body, icon, TOAST_MS)

    # -- IPC ---------------------------------------------------------------------------------
    def handle_command(self, command: str) -> None:
        if command == CMD_SHOW:
            self.open_window()
        elif command.startswith(CMD_TRIGGER_PREFIX):
            if command[len(CMD_TRIGGER_PREFIX):] == TRIGGER_REACT:
                self.splices.triggerReact()


def make_tray(icon: Any) -> Any:
    """A `QSystemTrayIcon` carrying the Strand tooltip, or None when no tray is available."""
    from PySide6.QtWidgets import QSystemTrayIcon

    if not QSystemTrayIcon.isSystemTrayAvailable():
        return None
    tray = QSystemTrayIcon(icon)
    tray.setToolTip(TRAY_TOOLTIP)
    return tray


def install_close_guard(window: Any, controller: TrayController) -> Any:
    """Hide `window` to the tray instead of closing it while `controller.hide_on_close`.

    An event filter is used because QML's `closing` signal carries a `QQuickCloseEvent` that
    PySide cannot convert (and so cannot veto). The guard is kept alive on the controller.
    """
    from PySide6.QtCore import QEvent, QObject

    class _CloseGuard(QObject):
        def eventFilter(self, obj: Any, event: Any) -> bool:  # noqa: N802 - Qt override
            if event.type() == QEvent.Type.Close and controller.hide_on_close:
                event.ignore()
                window.hide()
                return True
            return False

    guard = _CloseGuard(window)
    window.installEventFilter(guard)
    controller.close_guard = guard
    return guard
