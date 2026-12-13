"""Operator, systemd drop-in and endpoint/model resolution helpers (no Qt imports)."""

from __future__ import annotations

import getpass
import os
import stat
import tempfile
from collections.abc import Mapping
from pathlib import Path

from strand.config import Config

DEFAULT_MODEL = "gpt-4o-mini"
UDS_BASE_URL = "http://strand"


def operator_name(env: Mapping[str, str] | None = None) -> str:
    """Operator display name: explicit env override, else the capitalised login name, else `Operator`."""
    env = os.environ if env is None else env
    name = (env.get("STRAND_UI_OPERATOR") or "").strip()
    if not name:
        try:
            name = getpass.getuser().strip()
        except Exception:
            name = ""
        if name.lower() in ("root", ""):
            name = ""
        name = name[:1].upper() + name[1:]
    return name or "Operator"


def _tilde(path: str) -> str:
    """Collapse the home directory prefix to `~` and drop a trailing slash."""
    home = str(Path.home())
    path = path.rstrip("/") or "/"
    if path == home:
        return "~"
    return "~" + path[len(home):] if path.startswith(home + "/") else path


DROPIN_MARKER = "# Managed by Strand setup"


def _write_systemd_dropin(roots: list[str]) -> Path:
    """Write `strand.service.d/override.conf` adding the workspace roots to `ReadWritePaths=`.

    The list directive appends to the packaged unit's paths. The `-` prefix keeps the service
    starting if a root is missing. A pre-existing override that Strand did not write is kept as
    `override.conf.strand-bak`.
    """
    path = Path.home() / ".config" / "systemd" / "user" / "strand.service.d" / "override.conf"
    entries = []
    for root in roots:
        token = "-" + str(Path(root).expanduser()).replace("%", "%%")
        entries.append(f'"{token}"' if " " in token else token)
    text = f"{DROPIN_MARKER}\n[Service]\nReadWritePaths={' '.join(entries)}\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and DROPIN_MARKER not in path.read_text(encoding="utf-8", errors="replace"):
        os.replace(path, path.with_name(path.name + ".strand-bak"))
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".override-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def resolve_model(
    config: Config, env: Mapping[str, str] | None = None, explicit: str | None = None
) -> str:
    """Pick the chat model: explicit > $STRAND_UI_MODEL > config `model_default` > fallback."""
    env = os.environ if env is None else env
    for candidate in (explicit, env.get("STRAND_UI_MODEL"), config.model_default):
        if candidate and candidate.strip():
            return candidate.strip()
    return DEFAULT_MODEL


def resolve_endpoint(config: Config, env: Mapping[str, str] | None = None) -> tuple[str | None, str]:
    """Return `(uds_path, base_url)`. `uds_path` is None when the TCP fallback applies.

    The socket is used only when the daemon's socket path exists and is a socket.
    """
    path = config.effective_socket_path(env)
    if path:
        try:
            if stat.S_ISSOCK(os.stat(path).st_mode):
                return path, UDS_BASE_URL
        except OSError:
            pass
    return None, f"http://{config.host}:{config.port}"


def status_label(uds_path: str | None, base_url: str) -> str:
    return f"Connected: {os.path.basename(uds_path)}" if uds_path else f"Connected: {base_url[7:]}"


__all__ = [
    "DEFAULT_MODEL",
    "DROPIN_MARKER",
    "UDS_BASE_URL",
    "_tilde",
    "_write_systemd_dropin",
    "operator_name",
    "resolve_endpoint",
    "resolve_model",
    "status_label",
]
