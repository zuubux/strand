# Strand Constraints (Permanent Invariants & Non-Goals)

These are the negative boundaries and core laws of Strand. Every collaborator, human or AI, must read this file (with `ARCHITECTURE.md` and `.clinerules`) before writing code. A change that violates anything here is rejected, not negotiated.

## 1. Identity & Core Architectural Lane
- Strand is a sovereign, local, headless cognitive working-memory daemon. It runs as a `systemd` user service over a private UNIX domain socket (socket `0600`, parent directory `0700`).
- Strand is the sovereign cognitive working-memory **kernel**: `memory.db`, the `ContextResolver`, the `SessionLedger` and the UDS proxy. Nothing else belongs in the core.
- Desktop triggers, clipboard/screen sensors, host/service actuators and Persona orchestrators live **outside** Strand as standalone **Splices** (e.g. `strand-splice`) or MCP servers that talk to the daemon over `strand.sock`.
- `strand-workbench` remains Strand's reference workbench and diagnostics console, not a catch-all desktop shell.
- Strand is **NOT** an operating system, a desktop window manager or a visual orchestrator. That lane belongs to Aether.
- Strand is **NOT** a full-text filesystem scraper, a code AST repository, or a background daemon that indexes disks.

## 2. The Memory Graph Law (`memory.db`)
- `memory.db` stores **only** typed entities, directional edges, episodes, and high-level behavioral stances (`trait`, `directive`, `preference`).
- **Raw blobs never enter `memory.db`.** Code files, diff buffers, AST trees, terminal dumps and base64 image strings must never be written to any SQLite table. Physical truth stays on disk and in Git. Cognitive truth stays in SQLite.
- **Independent substrate.** Do not attach, sync or integrate secondary indexer databases (e.g. a Weaver DB). Live grounding happens just-in-time (JIT).

## 3. Filter for New Features and External Hooks (The 3 Laws)
Every proposal must pass **all three** criteria:

1. **Ephemeral Runtime vs. Durable Memory.** Transient data stays in memory for the active turn only. Only distilled relational takeaways persist to SQLite.
2. **Just-in-Time (JIT) Pull vs. Background Sync.** Never crawl, sync or duplicate local state in the background. Pull live, on demand, through fast scoped tools.
3. **Transport & Privacy Boundaries.** Preserve kernel-adjacent security: POSIX `0700`/`0600` file modes, the private local UDS socket, fail-closed egress and zero telemetry.

**Core vs. Splice decision gate.** Before the three laws apply, ask: does this capability truly belong in Strand's memory/proxy kernel, or should it be built as an external Splice (existing or new)? Triggers, sensors, actuators, UI/OS glue and persona orchestration default to a Splice. A Splice consumes only Strand's black-box UDS endpoints: `POST /v1/memory/probe`, `GET /v1/memory/entities`, `GET /v1/memory/episodes`, `GET /v1/memory/stats`, and `POST /v1/chat/completions`. Read-only Splices send `X-Strand-Distill: false`; explicit user-invoked write Splices may omit the header or send `X-Strand-Distill: true`. It never imports `strand` internals or touches `~/.config/strand/` directly. If the capability cannot be expressed through those endpoints, the proposal must justify a kernel change explicitly; client-specific logic is never that justification. `strand-workbench` is not an exception: it stays a workbench and diagnostics console.

## 4. Capability Ring Model for Host Awareness
| Ring | Scope | Rule |
|------|-------|------|
| **Ring 0: Ambient Read** | Autonomous, read-only | Restricted strictly to approved `workspace_roots` (`~/Projects/**`). Windowed pagination and hard size caps (e.g. max 8 KB per call). |
| **Ring 1: Git-Guarded Mutation** | Writes | Allowed only inside git-tracked repositories, with checkpoint/undo capability. |
| **Ring 2: Gated Shell & Egress** | Arbitrary shell, package managers, root | Requires explicit operator confirmation every time. |

Anything not covered by a ring is denied by default.
