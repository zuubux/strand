# Strand

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![Platform: Linux](https://img.shields.io/badge/platform-Linux%20%7C%20Wayland-informational)](#)

A quiet, local memory service for your LLM tools on Linux.

## What is Strand?

Strand is a background service for Linux. It runs on your machine and sits between your chat tools (terminal, editor, the bundled GUI) and an LLM. It intercepts `/v1/chat/completions` requests over a local UNIX socket, looks up what it already knows about you and your work in SQLite (with vector search), adds only the relevant new context to the prompt, and forwards the request. The LLM gets persistent working memory, and you don't have to repeat yourself.

## Why it exists

- **Saves tokens.** Only the relevant, not-yet-sent context is added to each prompt.
- **Keeps context across sessions.** Projects, hardware, people and preferences are remembered between sessions, tools and models.
- **Keeps your data on your machine.** Memory lives in one local SQLite file you own. Nothing leaves your machine except the chat request you make.

## Key features

- **Systemd user daemon** (`Type=notify`). It starts with your session and needs no root.
- **Local UNIX domain socket** at `$XDG_RUNTIME_DIR/strand/strand.sock` (directory `0700`, socket `0600`). Loopback TCP at `127.0.0.1:8088` is the fallback.
- **KDE/Wayland GUI companion** (`strand-workbench`) with keyboard shortcuts.
- **No external database server.** SQLite in WAL mode plus [`sqlite-vec`](https://github.com/asg017/sqlite-vec). Memory is stored as entities, edges and episodes. No Docker.
- **Fail-closed privacy.** Entities marked private are never injected unless a request explicitly opts in with `X-Strand-Allow-Private`. Corrupt metadata is treated as private. No telemetry.

## Architecture Overview

```mermaid
flowchart TD
    subgraph Client ["Desktop Workspace"]
        GUI["strand-workbench (Qt Quick / Wayland)"]
        CLI["strand-core chat / CLI"]
    end

    subgraph Daemon ["Strand Daemon (:systemd --user)"]
        UDS[("UNIX Socket\n0600 POSIX")]
        Proxy["Proxy Interceptor"]
        Ledger["SessionLedger\n(Context Delta)"]
        DB[("SQLite WAL\nmemory.db + sqlite-vec")]
    end

    subgraph Models ["Inference Engines"]
        Cloud["Frontier LLM (Claude / Gemini)"]
        Local["Local Extractor (Ollama / Qwen)"]
    end

    Client -->|IPC /health| UDS --> Proxy
    Proxy <--> Ledger
    Proxy <--> DB
    Proxy -->|Enriched Prompt Envelope| Cloud
    Cloud -.->|Background Distillation| Local --> DB
```

## Quickstart

### Prerequisites

- Linux with a `systemd --user` session
- Python 3.11 or newer
- `pipx` (`dnf install pipx`, `apt install pipx` or `pacman -S python-pipx`)
- Optional: [Ollama](https://ollama.com) for a local model

### Install

```bash
git clone https://github.com/zuubux/strand.git && cd strand && ./scripts/install.sh
```

The default is a **full-suite** install: `strand-core` (daemon and CLI), `strand-workbench`, and the `strand` desktop app and tray from [`strand-splice`](https://github.com/zuubux/strand-splice). `install.sh` uses a sibling `../strand-splice` checkout (or `--splice-dir PATH`) when present and otherwise clones it into a temporary directory. It also sets up the desktop entries, icon, systemd user service and embedding model, then runs `strand-core doctor`. It refuses to run as root and is safe to re-run.

| Flag | Effect |
|------|--------|
| `--core-only` | Install only `strand-core` and `strand-workbench` (headless servers). |
| `--splice-dir PATH` | Use a local `strand-splice` checkout. |
| `--editable` | Editable installs for development; requires a local `strand-splice` (sibling or `--splice-dir`) unless `--core-only`. |

Without systemd, run the daemon in the foreground with `strand-core daemon --diag`.

### Use

This repository ships two entrypoints: `strand-core` (daemon and operator CLI) and `strand-workbench` (window-only reference UI). The full-suite install adds `strand` (desktop app and system tray) from `strand-splice`; the core code never imports it. The installed `strand-workbench.desktop` sets `NoDisplay=true`, so `strand` is the sole visible Strand menu entry; the workbench is still launched via `strand` (Open Workbench) or `strand-workbench`.

```bash
strand-core doctor       # check the install, service, socket and database
strand-core chat         # interactive terminal chat
strand-workbench         # reference diagnostics and chat window (no tray)
```

In `strand-core chat`: `/help`, `/new`, `/private on|off`, `/stats`, `exit`. `Ctrl+C` aborts the current reply. In `strand-workbench`: `Ctrl+L` new session, `Ctrl+D` diagnostics, `Esc` abort.

Maintenance commands that work directly on the database (the daemon need not be running): `strand-core stats | list | inspect | drop | prune-stale | prune-decayed | embed-backfill | compact | config | logs`.

### Uninstall

```bash
./scripts/uninstall.sh           # removes the service, packages (including `strand-splice`), desktop entries and icon; keeps memory.db
./scripts/uninstall.sh --purge   # also deletes ~/.config/strand, ~/.local/share/strand and ~/.cache/strand and ~/.config/strand-splice (wipes memory.db)
```

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md): schema, modules, security rules.
- [CONSTRAINTS.md](CONSTRAINTS.md): what Strand will not do.
- [ROADMAP.md](ROADMAP.md): what is shipped and what is next.

## Development

```bash
pip install -e . pytest
QT_QPA_PLATFORM=offscreen pytest -W error
```

## Colophon

Strand was designed and built together by zuubux and a few AI partners, working as peers. It is released under the [MIT License](LICENSE).
