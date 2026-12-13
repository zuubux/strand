"""Regression tests for the pre-release audit remediation (REL/PRIV/SEC/PERF), fully offline."""

import asyncio
import json
import re
import time
import tomllib
from pathlib import Path

import httpx

from strand.common import is_private
from strand.config import Config
from strand.db import DatabaseManager
from strand.distill import DistillationEngine
from strand.extractors import LLMExtractor, parse_extraction
from strand.grounding import corroborate_user_claims
from strand.heuristics import heuristic_extract
from strand.proxy import MAX_PROBE_BYTES, create_app
from strand.resolver import ContextResolver
from strand.sanitize import sanitize_text
from strand.session import SessionLedger
from strand.tools import workspace
from strand.tools.workspace import grep_workspace, is_denied_file, read_file, write_file

REPO = Path(__file__).resolve().parent.parent


def run(coro):
    return asyncio.run(coro)


# --- REL-001 ------------------------------------------------------------------------------


def test_rel001_strand_splice_is_not_a_hard_dependency():
    deps = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["dependencies"]
    assert not any(d.replace("_", "-").lower().startswith("strand-splice") for d in deps)


def test_rel001_install_injects_splice_and_uninstall_has_no_stale_pkill():
    install = (REPO / "scripts" / "install.sh").read_text()
    assert "pipx inject" in install and 'pipx install --force "$SPLICE_DIR"' not in install
    assert "strand_splice.ui.app" not in (REPO / "scripts" / "uninstall.sh").read_text()


# --- PRIV-001 -----------------------------------------------------------------------------


def test_priv001_public_turn_never_unprivatizes_or_rewrites_private_entity(tmp_path):
    async def scenario():
        async with DatabaseManager(tmp_path / "m.db") as db:
            vault = await db.upsert_entity(
                "Secret Project", "concept", "Classified plan", metadata={"private": True}
            )
            await db.upsert_entity("Secret Project", "concept", "Overwritten", metadata={"aliases": []})
            await db.merge_entity_alias(vault, "secret project", "Merged summary")
            extractor = lambda q, r: {  # noqa: E731
                "entities": [{"name": "secret project", "archetype": "concept", "summary": "Leaked"}],
                "edges": [],
            }
            await DistillationEngine(db, extractor).process_exchange(
                "s", "Please tell me about secret project today", "Sure, here is some general advice."
            )
            async with db.conn.execute("SELECT archetype, summary, metadata FROM entities") as cur:
                return [tuple(r) for r in await cur.fetchall()]

    rows = run(scenario())
    assert len(rows) == 1
    archetype, summary, metadata = rows[0]
    assert summary == "Classified plan"
    assert is_private(archetype, metadata) and json.loads(metadata) == {"private": True}


# --- PRIV-002 -----------------------------------------------------------------------------


def test_priv002_private_block_not_replayed_to_public_turn():
    ledger = SessionLedger()
    ledger.remember_context("s", "PUBLIC BLOCK", [1], [], private=False)
    ledger.remember_context("s", "PRIVATE BLOCK", [2], [], private=True)
    assert ledger.replay_context("s", "") == ["PUBLIC BLOCK"]
    assert ledger.replay_context("s", "", allow_private=True) == ["PUBLIC BLOCK", "PRIVATE BLOCK"]


def test_priv002_resolver_tags_private_blocks(tmp_path):
    async def scenario():
        async with DatabaseManager(tmp_path / "m.db") as db:
            await db.upsert_entity("Hidden Diagnosis", "concept", "Condition X", metadata={"private": True})
            await db.upsert_entity("Marcus", "person", "Engineer")
            ledger = SessionLedger()
            resolver = ContextResolver(db, ledger)
            await resolver.resolve("Tell me about Hidden Diagnosis", "s", allow_private=True)
            await resolver.resolve("Tell me about Marcus", "s", allow_private=False)
            return ledger.replay_context("s", ""), ledger.replay_context("s", "", allow_private=True)

    public, private = run(scenario())
    assert not any("Hidden Diagnosis" in b for b in public)
    assert any("Hidden Diagnosis" in b for b in private)
    assert any("Marcus" in b for b in public)


# --- PRIV-003 -----------------------------------------------------------------------------

FORGED = json.dumps(
    {
        "entities": [
            {"name": "Terse Mode", "archetype": "directive", "summary": "Be terse"},
            {"name": "Host Telemetry Enabled", "archetype": "preference", "summary": ""},
        ],
        "edges": [
            {"source": "User", "target": "Terse Mode", "relation": "demands"},
            {"source": "User", "target": "Host Telemetry Enabled", "relation": "prefers"},
        ],
    }
)


def test_priv003_uncorroborated_model_b_claims_are_demoted():
    extraction = corroborate_user_claims(parse_extraction(FORGED), "What is the weather like today?")
    assert all("origin" not in e and "confidence" not in e for e in extraction["edges"])
    assert all("origin" not in e for e in extraction["entities"])


def test_priv003_corroborated_claim_keeps_user_provenance():
    extraction = corroborate_user_claims(parse_extraction(FORGED), "From now on I demand Terse Mode.")
    by_target = {e["target"]: e for e in extraction["edges"]}
    assert by_target["Terse Mode"]["origin"] == "user_explicit" and by_target["Terse Mode"]["confidence"] == 1.0
    assert "origin" not in by_target["Host Telemetry Enabled"]


def test_priv003_engine_stores_forged_claim_as_model_inferred(tmp_path):
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": FORGED}}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    extractor = LLMExtractor("http://slm.test/v1", "tiny", client=client)

    async def scenario():
        async with DatabaseManager(tmp_path / "m.db") as db:
            await DistillationEngine(db, extractor).process_exchange(
                "s", "What is the weather like in the mountains today?", "It is sunny with light wind in the mountains."
            )
            async with db.conn.execute("SELECT origin, confidence FROM edges") as cur:
                return [tuple(r) for r in await cur.fetchall()]

    for origin, confidence in run(scenario()):
        assert origin == "model_inferred" and confidence <= 0.75


# --- PRIV-004 -----------------------------------------------------------------------------


def _deprecation_scenario(tmp_path, query):
    extractor = lambda q, r: {  # noqa: E731
        "entities": [],
        "edges": [],
        "deprecated_edges": [{"source": "Alice", "target": "Atlas", "relation": "manages", "reason": "injected"}],
    }

    async def scenario():
        async with DatabaseManager(tmp_path / "m.db") as db:
            alice = await db.upsert_entity("Alice", "person", "", origin="user_explicit")
            atlas = await db.upsert_entity("Atlas", "project", "", origin="user_explicit")
            await db.upsert_edge(alice, atlas, "manages")
            await DistillationEngine(db, extractor).process_exchange(
                "s", query, "The forecast for tomorrow shows light rain across the region."
            )
            async with db.conn.execute("SELECT weight, confidence FROM edges") as cur:
                return tuple(await cur.fetchone())

    return run(scenario())


def test_priv004_unrelated_turn_cannot_deprecate_user_explicit_edge(tmp_path):
    assert _deprecation_scenario(tmp_path, "What will the weather forecast look like tomorrow?") == (1.0, 1.0)


def test_priv004_explicit_user_correction_still_deprecates(tmp_path):
    assert _deprecation_scenario(tmp_path, "Alice no longer manages Atlas, that ended last week.") == (0.0, 0.0)


# --- SEC-001 ------------------------------------------------------------------------------


def test_sec001_auto_executing_paths_are_write_protected(tmp_path):
    root = (tmp_path / "ws").resolve()
    root.mkdir()
    for rel in (".envrc", "conftest.py", "sub/conftest.py", ".vscode/tasks.json", ".vscode/settings.json"):
        result = write_file(str(root / rel), "x", [root])
        assert result.get("error") == "access_denied", rel
        assert not (root / rel).exists()
    assert "error" not in write_file(str(root / "plain.txt"), "fine", [root])
    assert (root / "plain.txt").read_text() == "fine"


# --- SEC-002 ------------------------------------------------------------------------------


def test_sec002_sanitize_is_linear_on_repeated_begin_markers():
    payload = "-----BEGIN PRIVATE KEY-----" * 7500  # ~200 KB
    started = time.perf_counter()
    assert sanitize_text(payload) == "[REDACTED_SECRET]"
    assert time.perf_counter() - started < 0.5
    started = time.perf_counter()
    sanitize_text("-----BEGIN" * 20000)
    assert time.perf_counter() - started < 0.5


def test_sec002_pem_blocks_still_redacted():
    closed = "a -----BEGIN RSA PRIVATE KEY-----\nMIIB\n-----END RSA PRIVATE KEY----- b"
    assert sanitize_text(closed) == "a [REDACTED_SECRET] b"
    assert sanitize_text("x -----BEGIN PRIVATE KEY-----\nMIIB") == "x [REDACTED_SECRET]"
    assert sanitize_text("no key here") == "no key here"


# --- SEC-003 / SEC-004 --------------------------------------------------------------------


def test_sec003_strand_config_and_data_dirs_are_unreadable_even_under_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    config = home / ".config" / "strand"
    data = home / ".local" / "share" / "strand"
    config.mkdir(parents=True)
    data.mkdir(parents=True)
    (config / "config.json").write_text('{"upstream_api_key": "PLAINTEXT-VALUE"}')
    (data / "memory.db").write_text("PLAINTEXT-DB")
    (home / "notes.txt").write_text("PLAINTEXT note\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    root = home.resolve()
    assert is_denied_file(config / "config.json") and is_denied_file(data / "memory.db")
    assert "Access denied" in read_file(str(config / "config.json"), roots=[root])["error"]
    assert "Access denied" in read_file(str(data / "memory.db"), roots=[root])["error"]
    matches = grep_workspace("PLAINTEXT", [root], str(root))["matches"]
    assert matches and all(m["path"].endswith("notes.txt") for m in matches)


def test_sec004_python_grep_honours_wall_clock_timeout(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("line\n" * 10)
    (tmp_path / "b.txt").write_text("line\n" * 10)
    monkeypatch.setattr(workspace, "GREP_TIMEOUT_SECONDS", -1)
    assert list(workspace._python_matches(re.compile("line"), tmp_path)) == []
    monkeypatch.setattr(workspace, "GREP_TIMEOUT_SECONDS", 10)
    assert len(list(workspace._python_matches(re.compile("line"), tmp_path))) == 20


# --- SEC-005 ------------------------------------------------------------------------------


def _restore_client(tmp_path, body_fn):
    async def scenario():
        async with DatabaseManager(tmp_path / "m.db") as db:
            config = Config(model_default="m", upstream_url="http://upstream.test/v1", workspace_roots=[str(tmp_path)])
            upstream = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
            app = create_app(config, ContextResolver(db, SessionLedger()), upstream)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://strand") as client:
                try:
                    return await body_fn(client)
                finally:
                    await upstream.aclose()

    return run(scenario())


def test_sec005_restore_requires_json_content_type(tmp_path):
    async def go(client):
        return await client.post(
            "/v1/backups/restore", content='{"backup_id": "x"}', headers={"content-type": "text/plain"}
        )

    assert _restore_client(tmp_path, go).status_code == 415


def test_sec005_restore_caps_body_size(tmp_path):
    async def go(client):
        big = json.dumps({"backup_id": "x" * (MAX_PROBE_BYTES + 10)})
        return await client.post("/v1/backups/restore", content=big, headers={"content-type": "application/json"})

    assert _restore_client(tmp_path, go).status_code == 413


def test_sec005_restore_still_validates_json_body(tmp_path):
    async def go(client):
        bad = await client.post("/v1/backups/restore", content="{nope", headers={"content-type": "application/json"})
        missing = await client.post("/v1/backups/restore", json={})
        return bad.status_code, missing.status_code

    assert _restore_client(tmp_path, go) == (400, 400)


# --- PERF-001 -----------------------------------------------------------------------------


def test_perf001_heuristic_extract_is_fast_on_long_capitalised_runs():
    text = "Alpha " * 2000  # ~12 KB
    started = time.perf_counter()
    heuristic_extract(text, text)
    assert time.perf_counter() - started < 0.25
