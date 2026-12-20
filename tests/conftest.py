"""Shared fixtures: the resolver's host wall clock is frozen so envelopes are deterministic."""

from datetime import datetime, timezone

import pytest

HOST_TIME_LINE = "[Host Temporal Context: Thursday, January 02, 2031 03:04:05 UTC]"


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2031, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

    def astimezone(self, tz=None):
        return self if tz is None else super().astimezone(tz)


@pytest.fixture(autouse=True)
def frozen_host_clock(monkeypatch):
    monkeypatch.setattr("strand.resolver.datetime", _FrozenDatetime)


@pytest.fixture(scope="session")
def qapp():
    """One process-wide `QApplication` shared by every Qt test module (OBS-TEST-023).

    `QQuickStyle.setStyle` is accepted only before the first QML load, so it is set here, before
    the application exists. `QApplication` is a superset of `QGuiApplication`, so the QML, tray and
    splices tests all share the same instance regardless of collection order.
    """
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtQuickControls2 import QQuickStyle
    from PySide6.QtWidgets import QApplication

    QQuickStyle.setStyle("Basic")
    return QApplication.instance() or QApplication([])
