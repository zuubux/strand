# Strand UX & Ergonomics Observations Log

This document tracks real-world friction points, visual bugs, design observations, and security/packaging findings captured during dogfooding sessions on a development workstation.

Lifecycle layout: the **Open Index** lists every non-resolved item; **Section 1** holds open and in-progress entries in full; **Section 2** is the Resolved Ledger (compact: component, fix, tests). Audit numbers (F-xx, R-x) stay in the headings.

## Open Index

| ID | Title | Status | Area |
|----|-------|--------|------|
| `OBS-UI-019` | Tiered Session History & Graph-Distilled Continuity Recall | Open (design planned) | `ui/bridge.py`, `main.qml`, `proxy.py`, `db.py` |
| `OBS-UI-020` | Slash-Command Autocomplete Popover (`/`) | Open (design planned) | `main.qml` (`inputDock`) |
| `OBS-UI-021` | Stale-Session Cue & Discoverable "New Chat" Action | Open (idea) | `main.qml`, `ui/bridge.py` |
| `OBS-CTX-022` | Confident Stale Incentives & Post-Correction Concession | Open (investigation) | `proxy.py`, `web_search` path |
| `OBS-POL-005` | Dynamic Persona Refinement & Long-Term Compaction (Phase 2) | In progress (Phase 1 done) | `compactor.py`, `distill.py`, `proxy.py` |

---

## 1. Open & In-Progress

### `OBS-UI-019`: Tiered Session History & Graph-Distilled Continuity Recall
- **Status:** Open (design planned)
- **Component:** `src/strand/ui/bridge.py`, `src/strand/ui/qml/main.qml`, `src/strand/proxy.py`, `src/strand/db.py`
- **Related:** `OBS-UI-021` (staleness cue, New Chat button), `OBS-UI-020` (`/new` discoverability)
- **Symptom:** Typing `/new` (or `Ctrl+L`) discards the active UI transcript with no way to browse or switch back to concurrent workstreams. Storing unbounded verbatim transcripts in `memory.db` would violate the core invariant that SQLite remains a lean cognitive graph rather than a raw chat log.
- **Design Plan:**
  - **Tier 1 (Hot Local Ring Buffer):** Maintain a client-side, capped ring buffer of the last 15–20 active sessions under `~/.local/share/strand/ui_sessions/` (`0700`/`0600`). Private turns (`/private on`) are never persisted to disk, and sessions aging past the cap are unlinked automatically so `memory.db` never stores raw message blobs.
  - **Tier 2 (Cold Graph Summary Card):** For aged sessions whose local transcript has rotated out (or older threads queried from `memory.db`'s `episodes` table), opening the session in the history drawer restores the thread window pinned with a **Distilled Continuity Card** at the top, synthesizing the episode narrative alongside interactive chips for the entities and edges touched during that session.
  - **Drawer UI:** Add a collapsible left session drawer in `main.qml` displaying recent and archived threads by date, derived title, and touched entities, rebinding `X-Session-Id` on selection.

### `OBS-UI-020`: Slash-Command Autocomplete Popover (`/`)
- **Status:** Open (design planned)
- **Component:** `src/strand/ui/qml/main.qml` (`inputDock`, `messageInput`)
- **Related:** `OBS-UI-021`, `OBS-UI-019`
- **Symptom:** Operators have to invoke `/help` or rely on memory to recall available client slash commands (`/new`, `/model`, `/private`, and others) and their argument syntax. Note: `/onboard` was removed by `OBS-ONB-009`; the registered command table is the source of truth.
- **Design Plan:**
  - When `messageInput.text` starts with `/` (prior to whitespace), float a compact, keyboard-navigable popover directly above `inputDock`.
  - Populate the list from the registered client command table with live prefix filtering as the user types, single-line syntax/description hints, and `Up`/`Down` + `Tab`/`Enter` selection to complete or execute the command.

### `OBS-UI-021`: Stale-Session Cue & Discoverable "New Chat" Action
- **Status:** Open (idea)
- **Refs:** Relates to `OBS-UI-019` (session history) and `OBS-UI-020` (`/new` discoverability)
- **Symptom:** Restoring the last conversation after multi-day idle is convenient, but offers no staleness cue; starting a fresh thread currently requires knowing `/new` or `Ctrl+L`.
- **Idea:** Keep last-session restore, add a subtle age/staleness indicator after idle thresholds, and add a restrained "New conversation" button in the chrome.

### `OBS-CTX-022`: Confident Stale Incentives & Post-Correction Concession
- **Status:** Open (investigation)
- **Symptom:** Strand asserted a mid-2025 vehicle lease incentive as current, then immediately agreed once corrected.
- **Investigation:** Verify whether `web_search` executed, inspect query/snippet freshness, and avoid treating immediate post-correction agreement as verified ground truth (especially for time-bound incentives/rules).

### `OBS-POL-005`: Dynamic Persona Refinement & Long-Term Compaction (Phase 2)
- **Status:** In progress. Phase 1 complete (bedrock anchor, dynamic graph precedence, critique deprecation with permanence markers; see `OBS-POL-010`, `OBS-POL-011`, `OBS-POL-013`). Phase 2 open.
- **Component:** `src/strand/proxy.py`, `distill.py`, `compactor.py`
- **Open Scope:** Phase 2 multi-episode compaction loop. Periodic synthesis should analyze multi-week conversational patterns, refine the operator profile, and gracefully decay inactive behavioral quirks.
- **Groundwork already resolved:** hourly background `compaction_sweep` (`OBS-POL-008`), 90-day decay of inferred traits (`OBS-POL-016`), compaction SLM payload (`OBS-CMP-021`).

---

## 2. Resolved Ledger

Entries are compact: component, fix, tests. Grouped by area; all entries are **Resolved** (64 headings; `OBS-POL-004 & OBS-POL-006` is combined).

### 2.1 Security, Privacy & Logging

### `SEC-NET-007`: Remote Markdown Image Fetching & Network Egress (Audit F-01)
- **Severity:** P0. **Component:** `src/strand/ui/qml/main.qml`, `src/strand/ui/bridge.py`
- **Fix:** Qt Quick's Markdown engine fetched remote `![](url)` images (IP leak / query-string exfiltration). `bridge.neutralize_images` (`IMAGE_RE`) rewrites Markdown images in every non-code segment (`![alt](url)` becomes `[image: alt]`, empty alt becomes `[image]`, reference-style too; URL dropped). Defense in depth: `app.install_egress_guard` installs a `QQmlNetworkAccessManagerFactory` that rewrites any request not using `file`/`qrc`/`data` to an unroutable URL.
- **Tests:** `tests/test_ui.py`

### `SEC-PRIV-007`: Outbound Secret Redaction & Workspace Tool File Deny-List (Audit F-02)
- **Severity:** P1. **Component:** `src/strand/proxy.py`, `src/strand/tools/workspace.py`, `src/strand/config.py`
- **Fix:** `is_denied_file` (case-insensitive: `.env*`, `*.pem`, `*.key`, `*.pkcs12`, `*.pfx`, `id_rsa*`, `id_ed25519*`, `id_ecdsa*`, `id_dsa*`, `*token*`, `*credential*`, `*secret*`, `.git/config`) is checked by `read_file` on requested and resolved paths (`Access denied: sensitive file policy`). `proxy._run_tool_call` passes every tool result through `sanitize_text`, gated by `Config.redact_secrets` (default `True`). Scope: tool outputs only; raw user prompts are not redacted. No schema change. See also `SEC-UI-009`.
- **Tests:** `tests/test_proxy_tools.py`

### `SEC-MEM-008`: Unbounded Assistant JSON Summary Ingestion (Audit F-04)
- **Severity:** P1. **Component:** `src/strand/distill.py` (`_upsert`), `src/strand/db.py` (`record_episode`)
- **Fix:** `_upsert` clamps summaries to `MAX_SUMMARY_LEN` (300); `record_episode` clamps narratives to `common.MAX_NARRATIVE_LEN` (600). No schema change.
- **Tests:** `test_json_block_summary_and_narrative_are_clamped` in `tests/test_distill.py`

### `SEC-PRIV-008`: Host Telemetry Preference Provenance Guard (Audit F-05)
- **Severity:** P1. **Component:** `src/strand/onboarding.py` (`telemetry_preference`), `src/strand/proxy.py`
- **Fix:** `telemetry_preference()` requires a `user_explicit` edge with confidence >= 1.0 whose source is an authenticated operator anchor (`person`, `user_explicit`, 1.0); `model_inferred` edges never enable telemetry.
- **Tests:** `tests/test_onboarding.py`

### `SEC-PERM-002`: Logging Directory `chmod 0700` Scoping (Audit F-07)
- **Severity:** P2. **Component:** `src/strand/logging.py` (`setup_logging`)
- **Fix:** `setup_logging` calls `perms.secure_parent_dir(log_path.parent)` (local import to avoid a cycle). Only managed `strand` dirs become `0700`; `$HOME`, `/tmp` etc. keep their mode (warning logged); log file stays `0600`. Builds on `SEC-PERM-001`.
- **Tests:** `tests/test_perms.py`

### `SEC-PERM-001`: Indiscriminate Parent Directory `chmod 0700`
- **Component:** `src/strand/db.py`, `daemon.py`, `config.py`, new `perms.py`
- **Fix:** `perms.secure_parent_dir()` tightens only directories named `strand` (never `$HOME`); unmanaged parents keep their mode with a warning; leaf files and sockets enforce `0600`. Extended to logging by `SEC-PERM-002`.

### `SEC-UI-009`: Dead UI Governance Checkboxes (Audit F-08)
- **Severity:** P2. **Component:** `src/strand/ui/qml/main.qml`, `src/strand/ui/bridge.py`
- **Fix:** Removed the `fail_closed_private` checkbox, label and bridge key (fail-closed privacy is an immutable invariant); `redact_secrets` and the decay selector map to live config keys (`SEC-PRIV-007`).
- **Tests:** `tests/test_ui.py`

### `SEC-MEM-009`: Episodic Residue Retention on Entity Drop (Audit F-09)
- **Severity:** P2. **Component:** `src/strand/db.py` (`drop_entity`)
- **Fix:** In one transaction, `drop_entity` strips the id from `episodes.extracted_entities`, deletes episodes that referenced only that entity, and replaces its name/aliases in remaining narratives with `[forgotten]`. `scrub_episodes=False` for the generic-User merge. No schema change.
- **Tests:** `tests/test_forgetting.py`

### `SEC-MEM-010`: Compactor Summary Overwrite of Private Entities (Audit F-11)
- **Severity:** P2. **Component:** `src/strand/compactor.py`, `src/strand/db.py` (`update_entity_summary`)
- **Fix:** `SessionCompactor` skips private entities in the entity-summary loop and operator focus summary; `db.update_entity_summary` also refuses (returns False) when any matching entity is private.
- **Tests:** `test_compaction_never_overwrites_private_entity_summaries` in `tests/test_compactor.py`

### `SEC-NET-008`: URL Credential Leakage in HTTP Exceptions (Audit F-14)
- **Severity:** P2. **Component:** `src/strand/proxy.py`, `extractors.py`, `compactor.py`, `common.py`
- **Fix:** `common.safe_exc` renders `Type: message` with embedded URLs passed through `common.mask_url` (moved from `cli`); used for logs and 502/stream error messages. See also `SEC-CLI-005`.
- **Tests:** `tests/test_proxy.py`, `tests/test_extractors.py`

### `SEC-PRIV-009`: CLI "Mark Private" Command (Audit F-17)
- **Severity:** P2. **Component:** `src/strand/cli.py`, `src/strand/db.py`
- **Fix:** `strand-core mark-private <name|id>` sets `metadata["private"] = true` via `db.update_entity_metadata`; unknown targets exit 1. No schema change.
- **Tests:** `tests/test_cli.py`

### `SEC-LOG-005`: Query Text Logging at INFO Level (Audit F-29)
- **Severity:** P2. **Component:** `src/strand/proxy.py`
- **Fix:** `INFO` logs `Incoming query length=%d session=%r`; the sanitized 80-char preview is `DEBUG` only. See also `SEC-LOG-004`.
- **Tests:** `tests/test_config_logging.py`, `tests/test_final_hardening.py`

### `SEC-LOG-004`: Cleartext Entity and Deprecation Leaks at INFO Verbosity
- **Component:** `src/strand/distill.py`, `src/strand/db.py`
- **Fix:** Entity-level extraction traces, alias merges and deprecation rationales demoted to `logger.debug()`; `INFO` keeps aggregate counts and session ids.

### `SEC-NET-006`: Unauthenticated Non-Loopback TCP Startup
- **Component:** `src/strand/daemon.py` (`enforce_bind_policy`)
- **Fix:** Refuses non-loopback TCP binds without an API key unless `--insecure-allow-unauthenticated` or `STRAND_INSECURE_ALLOW_UNAUTHENTICATED=1`.

### `SEC-CLI-005`: Plaintext Credentials in Diagnostic Commands
- **Component:** `src/strand/cli.py` (`mask_url`)
- **Fix:** Diagnostics parse URLs with `urllib.parse.urlsplit` and mask basic-auth passwords. The helper later moved to `common.mask_url` (`SEC-NET-008`).

### `SEC-CONF-008`: Short Secret Masking Information Leak
- **Component:** `src/strand/config.py` (`mask_secret`)
- **Fix:** Credentials under 16 characters are fully masked (`********`) with no head/tail slices.

### `SEC-PRIV-003`: Resolver Entry Points Default to Fail-Closed
- **Component:** `src/strand/resolver.py`
- **Fix:** Every resolver entry point defaults to `allow_private=False`.
- **Tests:** Omitting the parameter hides private entities and their edges.

### `SEC-PRIV-002`: Day-Zero Host Hardware Fingerprinting
- **Component:** `src/strand/proxy.py`, `host.py`, `config.py`, `session.py`, `ui/bridge.py`
- **Fix:** `Config.enable_host_telemetry` defaults to `False`; ambient context keeps only the hostname unless opted in via settings or headers. Preference provenance: `SEC-PRIV-008`.

### `SEC-CACHE-003`: Shared `/tmp/fastembed_cache` Isolation
- **Component:** `src/strand/embed.py` (`EmbeddingManager`), `packaging/systemd/strand.service`
- **Fix:** FastEmbed weights go to `~/.cache/strand/fastembed` (`0700`).

### `PUB-SAN-001`: Repository, Identity & Environment Sanitization Sweep
- **Component:** `src/strand/`, `tests/`, `packaging/systemd/strand.service`, docs
- **Fix:** Operator-specific names, hostnames, paths and fixtures replaced with neutral anchors (Alice, Bob, workstation-01, Kestrel). `strand.service` uses `/usr/bin/env python3 -m strand.daemon` and `%h`.

### 2.2 Memory, Context & Performance

### `ERG-CTX-005`: Multi-Turn Context Persistence & Token Optimization (Audit F-26)
- **Severity:** P1. **Component:** `src/strand/proxy.py`, `src/strand/session.py` (`SessionLedger`)
- **Fix:** `SessionLedger.remember_context` stores every injected block (cap 12000 chars; oldest dropped and un-seen). `proxy.py` compares the client's system/developer text with stored blocks and replays missing ones, oldest first, before the new delta; echoed prompts are not duplicated; evicting an entity drops its blocks. Bedrock pinning: `OBS-POL-011`.
- **Tests:** `tests/test_proxy.py`

### `PERF-RES-001`: In-Process Cache for Per-Request Full Table Scans (Audit F-24)
- **Severity:** P2. **Component:** `src/strand/resolver.py` (`match_entities`, `_private_ids`), `src/strand/db.py`
- **Fix:** `DatabaseManager.write_version` is a monotonic counter bumped when a `transaction()` ends (bookkeeping writes `touch_access`, `record_episode`, `mark_episodes_compacted` opt out via `graph=False`). `ContextResolver` caches an immutable snapshot (rows, casefolded terms/tokens, private id set) keyed by `(write_version, PRAGMA data_version)`, so other-process writes (e.g. `mark-private`) invalidate it. Private ids come from `PRIVATE_ENTITY_SQL`; matching and snapshot builds run in `asyncio.to_thread`. `allow_private=False` reads a pre-filtered public view. With `decay_enabled` the snapshot is rebuilt per request. No schema change.
- **Tests:** `tests/test_resolver.py`

### `ERG-IO-006`: Single-Line Large File Memory Spikes in Workspace Tool (Audit F-13)
- **Severity:** P2. **Component:** `src/strand/tools/workspace.py` (`read_file`)
- **Fix:** `read_file` uses `fh.readline(MAX_READ_BYTES + 1)` so at most 8 KiB + 1 byte of a line is buffered; over-long lines before `offset` are skipped in bounded chunks.
- **Tests:** `test_single_line_megabyte_file_is_read_with_bounded_buffer`, `test_read_file_never_requests_more_than_cap_per_readline` in `tests/test_tools.py`

### `OBS-RES-001`: Entity Resolution Misses Multi-Word / Alphanumeric Names in Natural Sentences
- **Component:** `src/strand/resolver.py`
- **Root cause:** Ranking under the `max_entities` cap sorted by confidence first, so `0.60` `model_inferred` `Keychron K2 Pro` / `Q1 Max` lost to higher-confidence single-token noise; also `MIN_TOKEN_LENGTH = 3` excluded `k2`/`q1`, and NBSP/tab/newline broke phrase matches. Lexical matching and vector thresholds were sound.
- **Fix:** Strong hits (exact multi-word phrase or 2+ distinct terms) rank ahead of weak single-token hits, then confidence/decay priority; `MODEL_TOKEN_LENGTH = 2` admits letter+digit tokens (`_is_usable_token`); whitespace normalised via `_fold`. Privacy unchanged.
- **Tests:** `tests/test_resolver.py` (`test_keychron_*`, `test_model_token_helper_*`, `test_private_multiword_*`), `tests/test_proxy.py` (`test_probe_endpoint_*keychron*`)

### `OBS-MEM-006`: False Edge Deprecations on Historical Items
- **Component:** `src/strand/extractors.py`, `resolver.py`, `db.py`
- **Fix:** Distillation keeps chronological statements (e.g. prior vehicle ownership) as active `previously_owned` edges; first-person assertions get `user_explicit` / `1.0`; archetype collection queries traverse active history edges.

### `OBS-CMP-021`: Qwen 3.5 Thinking Tokens Truncate Compaction JSON; Indefinite VRAM Retention
- **Component:** `src/strand/compactor.py` (`_ask_slm`, `parse_compaction`, `parse_compaction_output`)
- **Fix:** Compaction requests send `think: false`, `reasoning_effort: "none"`, `response_format: {"type": "json_object"}` and `keep_alive` (default `"2m"`, `SessionCompactor(keep_alive=...)`); parsers strip residual `<think>` blocks via `common.strip_think`. Limitation: `keep_alive` is an Ollama extension; `think` is ignored by servers without support. No schema change.
- **Tests:** `test_compaction_payload_disables_thinking_and_sets_keep_alive`, `test_compaction_keep_alive_is_configurable`, `test_think_prefixed_json_parses_cleanly`, `test_think_prefixed_slm_reply_compacts_session` in `tests/test_compactor.py`

### 2.3 Persona, Prompts & Stance

### `OBS-POL-010`: Conditional Bedrock (C3), `persona_prompt` Suppression (C1) & Prompt Centralization (R1, R2)
- **Component:** `src/strand/prompts.py` (new), `src/strand/common.py`, `src/strand/resolver.py`
- **Fix:** `BEDROCK_INVARIANT` moved to stdlib-only `prompts.py` (re-exported by `common.py`) as a positive peer-level register. `ContextResolver.resolve` always queues the Bedrock on Turn 1, even with an empty personality graph and no `persona_prompt`; `config.persona_prompt` is no longer suppressed by learned nodes and stays the baseline anchor at the top of `[Persona Stance]`. No schema change.
- **Tests:** updated to the new text/behavior plus new empty-graph Bedrock tests; 795 pass with `-W error`.

### `OBS-POL-011`: Bedrock Eviction Vulnerability in `SessionLedger` (Audit R1)
- **Component:** `src/strand/session.py`, `src/strand/resolver.py`
- **Fix:** `remember_context` evicts the oldest block that lacks `BEDROCK_ID`; Bedrock block is pinned and the newest block always kept. `BEDROCK_ID` moved to `session.py` (avoids a circular import). Intermediate blocks are still shed and un-seen. No schema change.
- **Tests:** `test_bedrock_block_is_pinned_while_intermediate_blocks_are_evicted` in `tests/test_resolver_session.py`; 796 pass with `-W error`.

### `OBS-POL-012`: Conversational Volley & Pacing Calibration of `BEDROCK_INVARIANT`
- **Component:** `src/strand/prompts.py`
- **Fix:** Bedrock directs back-and-forth cadence for open-ended discussion (1–2 short paragraphs, then check direction); lists/tables only for code/commands/specs; imperative tasks keep Task-Yield. No test changes; no schema change.

### `OBS-POL-013`: Model B Extractor Prompt Tiered Into Schema, Rules and Examples (Audit R5)
- **Component:** `src/strand/prompts.py`, `src/strand/extractors.py`, `src/strand/common.py`
- **Fix:** 5.2 KB extractor literal moved to `prompts.py` as `EXTRACTOR_SYSTEM_PROMPT` (~3.1 KB, ~40% smaller): JSON contract, rules A-D (facts vs. interaction rules, permanence and critiques, history vs. invalidation, forgetting) and three worked triples. A direct critique equals a permanence marker (new edge plus `deprecated_edges` entry); transient steering is ignored. `PERSONALITY_ARCHETYPES` / `FACTUAL_ARCHETYPES` live in `prompts.py` (re-exported by `common.py`); `extractors.SYSTEM_PROMPT` is an alias. No schema change.
- **Tests:** five prompt-text assertions in `tests/test_extractors.py` updated; 797 pass with `-W error`.

### `OBS-POL-004` & `OBS-POL-006`: Operator Identity Stance & Day Zero Anchoring
- **Component:** `src/strand/extractors.py`, `proxy.py`, `onboarding.py`
- **Fix:** Removed regex name heuristics; Model B identifies the operator, tags `person` / `user_explicit` / `1.0`, binds `operates_host`, merges the generic User node. Later superseded by the deterministic wizard (`OBS-ONB-009`).

### `OBS-POL-008`: Refocus `ACTIVE STANCE` on Organic Drift & Remove Directive Counter
- **Component:** `src/strand/ui/qml/main.qml` (`stanceFooter`), `src/strand/ui/bridge.py` (`refreshActiveStance`), `src/strand/compactor.py`, `src/strand/daemon.py`
- **Fix:** Removed the `N Active Directives in Memory` counter (`stanceFooter`, `activeStanceCount`) so the card is a quiet read-only mirror of learned traits (directives stay queryable via chat or `strand-core list`). `compaction_sweep` in `daemon.py` runs `SessionCompactor.compact_all()` hourly (fail-open, cancelled on shutdown) so passive compaction no longer needs the CLI. The multi-episode drift loop that distills preferences from ordinary turns remains open as `OBS-POL-005` Phase 2.
- **Stance card lineage:** `OBS-POL-008` (card purpose) -> `OBS-POL-014` (recent-first feed) -> `OBS-POL-015` (pill cloud) -> `OBS-POL-016` (decay).
- **Tests:** `tests/test_compactor.py`, `tests/test_ui.py`

### `OBS-POL-014`: Recent-First `ACTIVE STANCE` Feed with Provenance Tags
- **Component:** `src/strand/ui/bridge.py` (`_read_stance`), `src/strand/ui/qml/main.qml` (`stanceList`)
- **Fix:** Lists the 5 most recent active stance entries (`e.updated_at DESC, t.id DESC`) with `kind` = `explicit` (amber, `user_explicit` edges) or `derived` (cyan). No DDL. Row layout superseded by `OBS-POL-015`; part of the lineage in `OBS-POL-008`.

### `OBS-POL-015`: Wrapping Provenance Pill Cloud & Crisp 2-4 Word Trait Names
- **Component:** `src/strand/ui/qml/main.qml` (`stanceList`), `src/strand/ui/bridge.py` (`_read_stance`, `STANCE_LIMIT`), `src/strand/compactor.py`, `src/strand/prompts.py`
- **Fix:** Long summary sentences overflowed onto `FIBER RETENTION & BOUNDARIES`. `entities.summary` stays rich (injection, tooltips) while `entities.name` is a 2-4 word Title Case label in a clipped wrapping `Flow` of up to 10 pills (cyan `derived`, amber `explicit`; tooltip = full summary). `activeStanceNodes` returns `{label, summary, kind}` (old `text` key removed). Prompts request crisp names describing how the operator communicates, not topics. Supersedes `OBS-POL-014`. No DDL.
- **Tests:** updated tests; 844 pass with `-W error`.

### `OBS-POL-016`: 90-Day Background Decay of `model_inferred` Personality Traits Under Permanent
- **Component:** `src/strand/common.py` (`DERIVED_PERMANENT_HALF_LIFE_DAYS`, `DECAY_PRIORITY_FLOOR`, `is_derived_personality`), `src/strand/resolver.py` (`effective_priority`, `personality_entities`), `src/strand/ui/bridge.py` (`_read_stance`)
- **Fix:** With `decay_enabled = False`, unreinforced inferred traits injected forever. They now decay on a 90-day half-life even under Permanent and drop below `0.15` (~180 days of silence at confidence 0.6) from Turn 1 recall and the pill cloud; `touch_access` reinforces. Facts, edges and `user_explicit` nodes are undecayed. No DDL. Continues the `OBS-POL-008` lineage; related open work `OBS-POL-005` Phase 2.
- **Tests:** `tests/test_decay.py`, `tests/test_ui.py`

### 2.4 Onboarding & Service

### `OBS-ONB-008`: Eager Golden Retriever & Cross-Session Onboarding Amnesia
- **Component:** `src/strand/onboarding.py`, `src/strand/proxy.py`
- **Fix:** Added `is_onboarding_completed(db)` as a graduation gate (explicit operator AND resolved telemetry preference); the directive carried a Task-Yield constraint and question budget 0. **Superseded by `OBS-ONB-009`** (conversational onboarding removed).

### `OBS-ONB-009`: Conversational Onboarding Deprecated in Favor of Deterministic Setup Plates
- **Component:** `src/strand/onboarding.py`, `proxy.py`, `extractors.py`, `ui/bridge.py`, `ui/qml/main.qml`
- **Fix:** The 4-plate setup wizard configures the engine, operator entity and `operates_host` edge, telemetry choice and workspace roots. Removed `onboarding_directive()`, `is_onboarding_completed`, proxy onboarding session tracking, the `/onboard` command and `X-Strand-Mode: onboarding`, and Model B's operator-name special cases. Retained: `seed_operator_anchor`, `count_operators`, `reanchor_generic_user`, `telemetry_preference`. Supersedes `OBS-ONB-008`. No schema change.

### `OBS-SVC-007`: False-Positive Startup Reports & Static-Only Doctor
- **Component:** `src/strand/daemon.py`, `src/strand/cli.py`, `scripts/install.sh`, `packaging/systemd/strand.service`
- **Fix:** Unit is `Type=notify`; daemon sends `READY=1` after the socket listens and migrations finish. Installer polls `is-active` and dumps the last 15 journal lines (exit 1) on failure. `doctor` probes `GET /health` on the socket (0.5 s) and exits 1 when unreachable.

### `BUG-CLI-007`: Unhandled Traceback on Corrupt Node Metadata
- **Component:** `src/strand/cli.py` (`cmd_inspect`)
- **Fix:** `common.load_metadata` replaces raw `json.loads`; renders `metadata: {corrupted}`.

### `OBS-PKG-SPLIT-001`: `strand` Name Collision Between Core CLI and Desktop Shell
- **Component:** `pyproject.toml`, `src/strand/cli.py`, `src/strand/ui/app.py`, `packaging/`, `scripts/`
- **Fix:** Console scripts became `strand-core` and `strand-workbench` (`argparse` `prog` `strand-core`; `strand-workbench.desktop` replaces `strand.desktop`; `scripts/strand` -> `scripts/strand-core`; installer removes the legacy launcher). Systemd unit name, socket path, XDG dirs and DB schema unchanged; existing installs re-run `scripts/install.sh`.
- **Historical note:** The two-window split (workbench without tray here, tray in `strand-splice`) was later unified into a single `strand` desktop/tray app in this repo (ROADMAP `UNIFY-001`); `strand-core` stays the headless CLI and only `src/strand/ui/` imports `strand_splice.core`. The workbench-has-no-tray statements describe the superseded layout.

### `ERG-PATH-004`: Relative Path Sandbox Resolution Under `systemd --user`
- **Component:** `src/strand/tools/workspace.py` (`is_safe_path`)
- **Fix:** Relative paths resolve against all `workspace_roots` plus `os.getcwd()`, removing false 403s under a systemd user unit.

### 2.5 Workspace Tools Verification

### `WS-MUT-002`: Ring 1 Safe File Mutation Verification
- **Component:** `src/strand/tools/workspace.py` (`grep_workspace`, `write_file`, `patch_file`, `restore_backup`)
- **Fix/verified offline:** grep honors 20-match / 4 KB caps and the sandbox; writes outside roots, into `~/.config/strand/`, or to `.env*`/`*.key`/`id_rsa*` fail `access_denied`; ambiguous/missing patch blocks leave disk and journal untouched; snapshots `0600` in a `0700` dir; `restore_backup` reverts/redoes and refuses out-of-root targets; dirty git files refused. Limitation: ripgrep path tested only where `rg` exists (Python fallback always tested).

### `WS-LIFE-004`: Workspace File Lifecycle Verification
- **Component:** `src/strand/tools/workspace.py` (`make_directory`, `move_file`, `remove_file`, `write_file`, `restore_backup`)
- **Fix/verified offline:** nested `write_file` creates parents; `make_directory` idempotent and sandboxed; `move_file` refuses overwrites, deny-listed names, outside paths, dirty git files; `remove_file` journals a `0600` snapshot and refuses `.git/`, `.env*`, root dirs and `memory.db`; `restore_backup` revives originals. Limitation: only regular files are removable. 770 pass with `-W error`.

### `WS-IMG-005`: Headless Media Inspection & Ephemeral Eviction Verification (Phase 8B)
- **Component:** `src/strand/tools/workspace.py` (`read_image`, `read_file`), `src/strand/proxy.py` (`_run_tool_call_full`), `src/strand/session.py` (`compact_history`), `src/strand/distill.py` (`process_exchange`)
- **Fix/verified offline:** `read_image` returns data URIs for valid in-root images and fails closed on out-of-root, `.env*`-style, unsupported, mismatched or >10 MB files; `read_file` returns `binary_file` for images/PDFs. Turn N gets an `image_url` block, later turns only an `[Image: path inspected (mime, N KB)]` stub; data URIs are stripped before Model B; `memory.db` has no base64. Limitation: OpenAI-compatible shape only. 776 pass with `-W error`. Related: `NET-IMG-013`, `BUG-UI-018`.

### `WS-INFO-006`: Workspace Metadata Inspection Verification
- **Component:** `src/strand/tools/workspace.py` (`get_file_info`)
- **Fix/verified offline:** reports size, octal mode, UTC mtime, newline count; `line_count=None` for directories, binaries and files >2 MB; denied/out-of-root paths `access_denied`; missing `not_found`; no body returned. Limitation: final unterminated line is not counted. 779 pass with `-W error`.

### `WS-BATCH-007`: Batched File Reading Verification
- **Component:** `src/strand/tools/workspace.py` (`read_multiple_files`)
- **Fix/verified offline:** valid files in `files`; `not_found`, `access_denied`, `binary_file`, `file_too_large` in `errors`; 11 paths give `batch_too_large`; bodies never reach `memory.db`. Limitation: `lines` uses `splitlines()` so a final unterminated line counts. 782 pass with `-W error`.

### `WS-GLOB-008`: Pattern Search Verification
- **Component:** `src/strand/tools/workspace.py` (`glob_files`)
- **Fix/verified offline:** sorted matches with counts; cut at 200 with `truncated: true`; `.git/`, `.env*`, escaping symlinks and Strand config never match; out-of-root/`.git`/config bases `access_denied`; missing base `not_found`; empty, non-string or absolute patterns `invalid_arguments`. Limitation: regular files only; broad `**` bounded only by the 200 cap.

### `NET-IMG-013`: Upstream HTTP 413 from Oversized Base64 Images
- **Component:** `src/strand/tools/workspace.py` (`normalize_image`, `read_image`), `src/strand/ui/bridge.py` (`_image_data_uris`)
- **Fix:** Images over 1536 px or 1.5 MB are downscaled and re-encoded with `QImage` (JPEG q85, PNG if transparent and small); small images pass through byte-identical. Multi-image turns held to 6 MiB combined (progressive tiers), under the 10,485,760-byte upstream limit. No DDL; no blobs in `memory.db`.
- **Tests:** offline tests with 3000x2000 noise PNGs.

### 2.6 Proxy & HTTP API

### `OBS-API-001`: Ephemeral / No-Distill Query Header (`X-Strand-Distill: false`)
- **Component:** `src/strand/proxy.py`
- **Fix:** `_header_flag` parses `X-Strand-Distill` (default `true`; `false`/`0`/`no`/`off` disable). The flag reaches `schedule_distillation` on streaming and non-streaming `relay` paths; when `false` it logs a skip and returns. Resolution, ledger delta and `allow_private` (only `X-Strand-Allow-Private`) unchanged. No DDL.
- **Tests:** `tests/test_proxy.py` (`test_distill_*`)

### `OBS-API-002`: Default Model Fallback on `/v1/chat/completions`
- **Component:** `src/strand/proxy.py` (`chat_completions`)
- **Fix:** Omitted, `null`, blank or case-insensitive `"default"` `model` falls back to stripped `config.model_default`; if empty, local 400 (`invalid_request_error`) before resolution/upstream; non-string `model` is 400. No DDL. Fixtures omitting `model` now set `model_default="test-model"`; no assertions relaxed.
- **Tests:** `test_missing_or_default_model_uses_config_model_default`, `test_missing_model_without_model_default_returns_400_locally` in `tests/test_proxy.py`

### `OBS-API-003`: Local-Only Memory Probe Endpoint (`POST /v1/memory/probe`)
- **Component:** `src/strand/proxy.py`, `src/strand/resolver.py` (`ContextResolver.probe`)
- **Fix:** Read-only probe reusing the lexical + `sqlite-vec` matcher and `get_entity_subgraph` (one hop, active edges). Bearer auth, `application/json` (415), 64 KiB cap (413), 400 on bad JSON/missing `query`/non-integer `limit`, `limit` clamped 1..20 (default 5), fail-closed privacy (`X-Strand-Allow-Private: true` only). Never touches `SessionLedger`/`touch_access`, upstream or distillation; generic 500. No DDL. Ranking fix: `OBS-RES-001`.
- **Tests:** `tests/test_proxy.py` (`test_probe_*`)

### `OBS-API-004`: Read-Only Graph Enumeration & Stats Endpoints (`GET /v1/memory/entities`, `GET /v1/memory/stats`)
- **Component:** `src/strand/proxy.py`, `src/strand/db.py` (`list_entities`, `graph_stats`), `src/strand/resolver.py`
- **Fix:** `entities` supports `archetype`, `min_confidence` (finite 0..1), `limit` (default 20, clamp 1..100), `offset >= 0`, `sort` (`updated|confidence|name`) and returns `{entities, count, total}` with `edge_count`; `stats` returns entity/edge/episode counts by archetype. Private entities hidden unless `X-Strand-Allow-Private: true`; 400 on bad params; no ledger mutation; generic 500. No schema change.
- **Tests:** `tests/test_proxy.py` (OBS-API-004 section)

### `OBS-API-005`: Read-Only Episode Listing Endpoint (`GET /v1/memory/episodes`)
- **Component:** `src/strand/proxy.py`, `src/strand/db.py` (`list_episodes`), `src/strand/resolver.py`
- **Fix:** Newest-first `{episodes, count, total}` with filters `query`, `entity` (name/alias/id), `since_days`, `limit` (default 20, clamp 1..100), `offset`. Episodes referencing private (or malformed `extracted_entities`) hidden unless `X-Strand-Allow-Private: true`; 400 on invalid params; generic 500 (`episodes_error`); read-only. No schema change. Sibling of `OBS-API-004`.
- **Tests:** `tests/test_proxy.py` (OBS-API-005 section)

### `OBS-TOOL-001`: Empty Completion When the Tool Loop Hits `MAX_TOOL_ITERATIONS` (Gemini OpenAI-compat)
- **Component:** `src/strand/proxy.py`, `src/strand/tools/workspace.py`
- **Symptom:** UI showed "No response returned by upstream model." after paging a ~58 KB file; the forced final pass sent `tool_choice: "none"` with `tools`, and `gemini-flash-lite-latest` returned HTTP 200 with zero tokens; five 8 KB rounds were also too few.
- **Fix:** `MAX_TOOL_ITERATIONS` is `8`; completed empty turns log a warning (status, rounds, forced flag); `read_file` description prefers `grep_workspace` for files over 16 KB. The guard-pass shape was later corrected by `OBS-API-GEMINI-GUARD` (below), which supersedes the "pop `tools`" approach recorded originally.
- **Tests:** `tests/test_proxy_tools.py` (`test_loop_guard_*`); no schema change.

### `OBS-API-GEMINI-GUARD`: Empty Forced Synthesis on Gemini's OpenAI-Compatible Endpoint
- **Component:** `src/strand/proxy.py` (tool-loop `guard` pass)
- **Symptom:** Stripping `tools` from the terminal `guard` request while `role: "tool"` messages were present made `generativelanguage.googleapis.com/v1beta/openai` return an empty 0-token completion; empty completions from any model were relayed as an empty body. Follow-up to `OBS-TOOL-001`.
- **Fix:** The `guard` pass keeps `tools`, drops `tool_choice` and appends a user turn requesting a direct answer without tools. Empty completions with no tool calls yield a fallback assistant message (SSE or JSON) explaining the step limit. Tool names/redacted args log at `DEBUG` only. No schema change.
- **Tests:** `tests/test_proxy_tools.py` (`test_loop_guard_*`, `test_guard_empty_final_answer_streams_fallback_sse`)

### 2.7 Desktop UI

### `BUG-UI-001`: Input Dock Premature Wrap & Row-Height Jitter
- **Component:** `src/strand/ui/qml/main.qml`
- **Fix:** `messageInput.rightPadding` collapses to `14px` when text is present; dock is a centered container with smooth expansion.

### `OBS-UI-002`: Transcript Presentation (Unboxed Text vs. Cards)
- **Component:** `src/strand/ui/qml/main.qml`, `bridge.py`
- **Fix:** Prose in adaptive assistant bubbles (#13171f); code/tables in slate cards (#0c0f14) with identity headers. `split_blocks` tags prose paragraphs ending in `?` as `is_pivot`: continuous prose 8px, pivot ~18px, technical card transitions 14px, speaker change 30px; bubble padding 16px/12px. Width follow-up: `OBS-UI-014`.

### `OBS-ERG-003`: Stream Throughput Pacing & Grounding Transparency
- **Component:** `src/strand/ui/bridge.py`, `main.qml`
- **Fix:** Client-side pacing at ~67 tokens/sec with Tab flush; `X-Strand-Grounding` ~150 ms pip pulse. Follow-up: `Bridge._drain_text` extends each tick to the word boundary, debits actual released length (credit may go negative), caps unbroken runs at `MAX_WORD_CHARS` (24); `flush_stream()` and `pace_tps=0` unchanged; proxy unthrottled.

### `OBS-UI-006`: Diagnostics Slide-Out Legibility & Canvas Interference
- **Component:** `src/strand/ui/qml/main.qml` (`telemetryDrawer`)
- **Fix:** Header retitled "TELEMETRY", background opacity 0.96 (#0d1117), margin collisions resolved.

### `OBS-UI-014`: Rigid Assistant Bubble Width
- **Component:** `src/strand/ui/qml/main.qml` (`proseBubble`)
- **Fix:** The delegate `Loader` overrode width bindings. `proseBubble` is split into outer `pbRoot` (full slot width) and inner `pb` card sized from `TextMetrics`, clamped between `minBubbleWidth` (56px) and `maxBubbleWidth` (`list.width * 0.78`).
- **Tests:** `test_qml_assistant_prose_bubble_hugs_content` in `tests/test_ui.py`

### `OBS-UI-015`: Input Dock Gating During Onboarding
- **Component:** `src/strand/ui/qml/main.qml` (input dock, first-run setup)
- **Fix:** Dock `visible: bridge.isConfigured`; input `activeFocusOnTab`/`enabled` bound to `bridge.isConfigured`; on completion focus moves via `Qt.callLater` + `forceActiveFocus()`.

### `OBS-UI-016`: Attachment Ingestion Limited to a Small Dock Drop Target
- **Component:** `src/strand/ui/qml/main.qml` (`windowDropArea`, `attachButton`, `attachDialog`, `messageInput`), `src/strand/ui/bridge.py` (`pasteClipboardImage`, `primaryRootUrl`)
- **Fix:** Window-wide `DropArea` (z 50; disabled under drawer/settings; non-blocking), `+` file picker, and `Ctrl+V` image staging into `<first_root>/.strand_staging/` (dir `0700`, PNG `0600`). Dock geometry unchanged (`BUG-UI-001`). Extended by `OBS-UI-017`.
- **Tests:** `tests/test_ui.py` (`test_paste_clipboard_*`, `test_primary_root_url`, `test_qml_window_drop_area_and_attach_controls`)

### `OBS-UI-017`: Out-of-Workspace Attachments, Drag-Over Watermark and Test Teardown Segfault
- **Component:** `src/strand/ui/bridge.py` (`inspectDroppedFile`, `_stage_copy`, `_cleanup_staging`, `_attachment_preamble`), `src/strand/ui/qml/main.qml`, `tests/test_ui.py` (`_drain_bridges`)
- **Fix:** `inspectDroppedFile` applies `is_denied_file()` first (`denied_file`); in-root files use canonical paths; other regular files up to `MAX_STAGE_BYTES` (25 MiB) are copied (`O_EXCL`, `0600`) to `<primary_root>/.strand_staging/<ns-timestamp>_<name>`; staged copies deleted on `newConversation()`/`shutdown()`; no root gives `outside_workspace`. Empty-state text fades (120 ms) while `windowDropArea.containsDrag`. `_drain_bridges` stops timers, shuts down, `deleteLater()`s, flushes `DeferredDelete`, `gc.collect()`, then `processEvents()`, fixing the teardown segfault. `SEC-NET-007`, `is_safe_path`, deny-list unchanged. Multi-attachment preamble later replaced by inline parts (`BUG-UI-018`).
- **Tests:** `tests/test_ui.py` (`test_out_of_workspace_drop_*`, `test_denied_files_never_staged`, `test_multi_attachment_preamble_requests_parallel_reads`)

### `BUG-UI-018`: Multi-Image Attachments Returned an Empty Completion; Misleading Empty-Turn Notice
- **Component:** `src/strand/ui/bridge.py` (`sendMessage`, `_start_turn`, `_image_data_uris`, `_attachment_preamble`), `src/strand/ui/qml/main.qml` (`emptyNotice`)
- **Fix:** Images are validated via `read_image` and sent as `image_url` data-URI parts next to the text part; non-images keep the `[Attached files ...]` `read_file` header. `Bridge.history` stores no base64; `SessionLedger.compact_history` evicts user `image_url` parts on turn 2+. Notice now reads "No response returned by upstream model." No DDL.
- **Tests:** `tests/test_ui.py` (`test_send_message_images_are_inline_multimodal_parts`, `test_compact_history_evicts_user_image_url_parts`, `test_attachment_preamble_lists_only_non_images`, `test_empty_turn_notice_is_upstream_accurate`)

### `OBS-UI-MODEL-SYNC`: Save Routing Left the Live Model on the Previous Default
- **Component:** `src/strand/ui/bridge.py` (`saveConfig`, `setModel`)
- **Fix:** `saveConfig` refreshes in-memory config and re-resolves the session model via `setModel(resolve_model(..., explicit=self._explicit_model))` when `model_default` changed, emitting `modelChanged` only on change; constructor `model=` or `$STRAND_UI_MODEL` still pins. Atomic `0600` write unchanged.
- **Tests:** `tests/test_ui.py::test_save_config_model_default_syncs_live_model`