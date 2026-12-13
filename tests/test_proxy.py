import asyncio
import json
import time
from contextlib import asynccontextmanager

import httpx

from strand.config import Config
from strand.db import DatabaseManager
from strand.proxy import create_app
from strand.resolver import ContextResolver
from strand.session import SessionLedger

SSE_BODY = b'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\ndata: [DONE]\n\n'


def run(coro):
    return asyncio.run(coro)


@asynccontextmanager
async def proxy_client(db_path, upstream_handler, **config_kwargs):
    """Yield (client, seen_upstream_requests); ASGITransport skips lifespan, so manage the DB here."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return upstream_handler(request)

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with DatabaseManager(db_path) as db:
        await db.upsert_entity("Marcus", "person", "Staff engineer")
        resolver = ContextResolver(db, SessionLedger())
        config_kwargs.setdefault("upstream_url", "http://upstream.test/v1")
        config_kwargs.setdefault("model_default", "test-model")  # OBS-API-002: many tests omit "model"
        config = Config(upstream_api_key="sk-test", **config_kwargs)
        app = create_app(config, resolver, upstream)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://strand") as client:
            try:
                yield client, seen
            finally:
                await upstream.aclose()


def ok_json(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}}]})


def body_of(request: httpx.Request) -> dict:
    return json.loads(request.content)


def test_health_returns_ok(tmp_path):
    async def scenario():
        async with proxy_client(tmp_path / "m.db", ok_json) as (client, _):
            return await client.get("/health")

    response = run(scenario())
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_injects_context_as_new_system_message_and_forwards_auth(tmp_path):
    async def scenario():
        async with proxy_client(tmp_path / "m.db", ok_json) as (client, seen):
            response = await client.post(
                "/v1/chat/completions",
                json={"model": "m", "messages": [{"role": "user", "content": "Prep my 1-on-1 with Marcus"}]},
            )
            return response, seen

    response, seen = run(scenario())
    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "ok"
    (request,) = seen
    assert str(request.url) == "http://upstream.test/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer sk-test"
    messages = body_of(request)["messages"]
    assert messages[0]["role"] == "system"
    assert "Marcus (person): Staff engineer" in messages[0]["content"]
    assert messages[1] == {"role": "user", "content": "Prep my 1-on-1 with Marcus"}


def test_prepends_to_existing_system_message_and_strips_session_id(tmp_path):
    async def scenario():
        async with proxy_client(tmp_path / "m.db", ok_json) as (client, seen):
            await client.post(
                "/v1/chat/completions",
                json={
                    "session_id": "abc",
                    "messages": [
                        {"role": "system", "content": "Be terse."},
                        {"role": "user", "content": "Tell me about Marcus"},
                    ],
                },
            )
            return seen

    (request,) = run(scenario())
    payload = body_of(request)
    assert "session_id" not in payload
    system = payload["messages"][0]["content"]
    assert system.startswith("## Strand Memory")
    assert system.endswith("Be terse.")
    assert len(payload["messages"]) == 2


def test_second_turn_does_not_reinject_and_header_sessions_are_isolated(tmp_path):
    async def scenario():
        async with proxy_client(tmp_path / "m.db", ok_json) as (client, seen):
            body = {"messages": [{"role": "user", "content": "Marcus again"}]}
            await client.post("/v1/chat/completions", json=body, headers={"X-Session-ID": "a"})
            await client.post("/v1/chat/completions", json=body, headers={"X-Session-ID": "a"})
            await client.post("/v1/chat/completions", json=body, headers={"X-Session-ID": "b"})
            return [body_of(r)["messages"] for r in seen]

    turn1, turn2, other = run(scenario())
    assert turn1[0]["role"] == "system"
    # ERG-CTX-005: the client dropped our system prompt, so the same block is replayed (not re-resolved).
    assert turn2[0] == turn1[0] and turn2[1:] == [{"role": "user", "content": "Marcus again"}]
    assert other[0]["role"] == "system"


def test_three_turn_user_assistant_history_keeps_working_memory(tmp_path):
    """ERG-CTX-005: clients resend only user/assistant turns; memory must stay in the system prompt."""

    async def scenario():
        async with proxy_client(tmp_path / "m.db", ok_json) as (client, seen):
            history = [{"role": "user", "content": "Tell me about Marcus"}]
            for reply, follow_up in (("Staff engineer.", "And Marcus again?"), ("Still him.", "One more on Marcus")):
                await client.post("/v1/chat/completions", json={"messages": history})
                history = [*history, {"role": "assistant", "content": reply}, {"role": "user", "content": follow_up}]
            await client.post("/v1/chat/completions", json={"messages": history})
            return [body_of(r)["messages"] for r in seen]

    turn1, turn2, turn3 = run(scenario())
    for messages in (turn1, turn2, turn3):
        assert messages[0]["role"] == "system"
        assert "Marcus" in messages[0]["content"] and "Staff engineer" in messages[0]["content"]
        assert [m["role"] for m in messages[1:] if m["role"] == "system"] == []
    assert turn3[0]["content"].count("## Strand Memory") == 1
    assert [m["role"] for m in turn3[1:]] == ["user", "assistant", "user", "assistant", "user"]


def test_client_preserved_system_prompt_is_not_duplicated(tmp_path):
    async def scenario():
        async with proxy_client(tmp_path / "m.db", ok_json) as (client, seen):
            user = {"role": "user", "content": "Marcus again"}
            await client.post("/v1/chat/completions", json={"messages": [user]})
            echoed = body_of(seen[0])["messages"]
            await client.post("/v1/chat/completions", json={"messages": [*echoed, user]})
            return body_of(seen[1])["messages"], echoed

    turn2, echoed = run(scenario())
    assert turn2 == [*echoed, {"role": "user", "content": "Marcus again"}]


def test_streaming_sse_passes_through(tmp_path):
    def upstream(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=httpx.ByteStream(SSE_BODY), headers={"content-type": "text/event-stream"})

    async def scenario():
        async with proxy_client(tmp_path / "m.db", upstream) as (client, seen):
            async with client.stream(
                "POST",
                "/v1/chat/completions",
                json={"stream": True, "messages": [{"role": "user", "content": "Marcus"}]},
            ) as response:
                raw = b"".join([chunk async for chunk in response.aiter_bytes()])
                return response, raw, seen

    response, raw, seen = run(scenario())
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert raw == SSE_BODY
    assert body_of(seen[0])["stream"] is True


def test_upstream_error_is_passed_through_and_does_not_taint_session(tmp_path):
    state = {"fail": True}

    def upstream(request: httpx.Request) -> httpx.Response:
        if state["fail"]:
            return httpx.Response(429, json={"error": {"message": "rate limited"}})
        return ok_json(request)

    async def scenario():
        async with proxy_client(tmp_path / "m.db", upstream) as (client, seen):
            body = {"messages": [{"role": "user", "content": "Marcus"}]}
            failed = await client.post("/v1/chat/completions", json=body)
            state["fail"] = False
            retry = await client.post("/v1/chat/completions", json=body)
            return failed, retry, seen

    failed, retry, seen = run(scenario())
    assert failed.status_code == 429
    assert failed.json() == {"error": {"message": "rate limited"}}
    assert retry.status_code == 200
    # The failed turn never reached the model, so the retry must replay the context.
    assert body_of(seen[1])["messages"][0]["role"] == "system"


def test_upstream_connection_failure_returns_502(tmp_path):
    def upstream(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    async def scenario():
        async with proxy_client(tmp_path / "m.db", upstream) as (client, _):
            return await client.post(
                "/v1/chat/completions", json={"messages": [{"role": "user", "content": "Marcus"}]}
            )

    response = run(scenario())
    assert response.status_code == 502
    assert response.json()["error"]["type"] == "upstream_error"


def test_invalid_requests_return_400(tmp_path):
    async def scenario():
        async with proxy_client(tmp_path / "m.db", ok_json) as (client, seen):
            bad_json = await client.post(
                "/v1/chat/completions", content=b"{nope", headers={"Content-Type": "application/json"}
            )
            no_messages = await client.post("/v1/chat/completions", json={"model": "m"})
            return bad_json, no_messages, seen

    bad_json, no_messages, seen = run(scenario())
    assert bad_json.status_code == 400 and no_messages.status_code == 400
    assert seen == []


def test_config_from_env_defaults_and_overrides():
    defaults = Config.from_env({})
    assert (defaults.host, defaults.port) == ("127.0.0.1", 8088)
    assert defaults.upstream_url == "https://api.openai.com/v1"
    assert defaults.db_path == "~/.config/strand/memory.db"

    custom = Config.from_env(
        {
            "STRAND_UPSTREAM_URL": "http://x/v1",
            "STRAND_UPSTREAM_API_KEY": "k",
            "STRAND_PORT": "9000",
            "STRAND_HOST": "0.0.0.0",
            "STRAND_DB_PATH": "/tmp/db",
        }
    )
    assert custom == Config("http://x/v1", "k", "0.0.0.0", 9000, "/tmp/db")


def test_delta_log_fields_count_personality_and_working_memory():
    from strand.proxy import _delta_log_fields

    delta = (
        "## Strand Memory\n[Persona Stance]\nAnchor prompt\n- Dry Wit: calm\n"
        "[Operational Directives]\n- a: x\n- b: y\n[Interaction Preferences]\n- Nm: z\n"
        "[Working Memory]\nEntities:\n- Acme (vehicle): W34\nRelations:\n- User -drives-> Acme\n- A -b-> C"
    )
    assert _delta_log_fields(delta) == "entities=1 edges=2 traits=2 directives=2 preferences=1"
    plain = "## Strand Memory\nEntities:\n- A (person): x\n- B (person): y\nRelations:\n- A -knows-> B"
    assert _delta_log_fields(plain) == "entities=2 edges=1"
    assert _delta_log_fields("") == "entities=0 edges=0"


HOST = {"user": "alice", "hostname": "workstation-01", "os": "Fedora Linux 44"}


def _systems(seen):
    return [body_of(r)["messages"][0]["content"] for r in seen]


async def _post_chat(client, text, headers=None, history=()):
    messages = [*history, {"role": "user", "content": text}]
    return await client.post("/v1/chat/completions", json={"messages": messages, "session_id": "s"}, headers=headers or {})


def test_fresh_session_has_no_onboarding_directive(tmp_path):
    async def scenario():
        seen: list[httpx.Request] = []
        upstream = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: (seen.append(r), ok_json(r))[1]))
        async with DatabaseManager(tmp_path / "m.db") as db:
            app = create_app(Config(model_default="test-model", upstream_url="http://upstream.test/v1"), ContextResolver(db, SessionLedger()), upstream)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://strand") as client:
                await _post_chat(client, "hello there", {"X-Strand-Mode": "onboarding"})
                await asyncio.gather(*app.state.background_tasks)
            await upstream.aclose()
        return _systems(seen)

    (system,) = run(scenario())
    for text in ("Onboarding Directive", "What should I call you?", "TASK-YIELD", "Intent Triage"):
        assert text not in system


def _model_b_operator(request):
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "entities": [
                                    {"name": "Alice", "archetype": "person", "origin": "user_explicit", "confidence": 1.0}
                                ],
                                "edges": [{"source": "Alice", "target": "workstation-01", "relation": "operates_host"}],
                            }
                        )
                    }
                }
            ]
        },
    )


def test_model_b_operator_folds_generic_user(tmp_path, monkeypatch):
    import strand.extractors as ex
    from strand.distill import DistillationEngine
    from strand.extractors import LLMExtractor
    from strand.onboarding import count_operators

    monkeypatch.setattr(ex, "get_host_context", lambda: dict(HOST))

    async def scenario():
        def greeting(_: httpx.Request) -> httpx.Response:
            text = "Nice to meet you, Alice. I run locally on workstation-01 as your sovereign working memory."
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": text}}]})

        upstream = httpx.AsyncClient(transport=httpx.MockTransport(greeting))
        slm = httpx.AsyncClient(transport=httpx.MockTransport(_model_b_operator))
        async with DatabaseManager(tmp_path / "b.db") as db:
            generic = await db.upsert_entity("User", "person", "generic", origin="model_inferred", confidence=0.6)
            rule = await db.upsert_entity("No apologies", "directive", "never apologize")
            await db.upsert_edge(generic, rule, "demands")
            engine = DistillationEngine(db, extractor=LLMExtractor("http://slm.test/v1", "tiny", client=slm))
            app = create_app(
                Config(model_default="test-model", upstream_url="http://upstream.test/v1"), ContextResolver(db, SessionLedger()), upstream, engine
            )
            history = [
                {"role": "user", "content": "hello there"},
                {"role": "assistant", "content": "Hello."},
                {"role": "user", "content": "Call me Alice"},
            ]
            before = await count_operators(db)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://strand") as client:
                await client.post("/v1/chat/completions", json={"messages": history, "session_id": "s"})
                await asyncio.gather(*app.state.background_tasks)
            await upstream.aclose()
            await slm.aclose()
            async with db.conn.execute("SELECT name FROM entities WHERE archetype = 'person'") as cur:
                people = [r[0] for r in await cur.fetchall()]
            async with db.conn.execute(
                "SELECT s.name, t.name, e.relation FROM edges e JOIN entities s ON s.id = e.source_id "
                "JOIN entities t ON t.id = e.target_id"
            ) as cur:
                edges = {tuple(r) for r in await cur.fetchall()}
            return before, await count_operators(db), people, edges

    before, after, people, edges = run(scenario())
    assert before == 0 and after > 0
    assert people == ["Alice"]
    assert ("Alice", "workstation-01", "operates_host") in edges
    assert ("Alice", "No apologies", "demands") in edges


def test_proxy_has_no_procedural_name_interceptors():
    import strand.proxy as proxy_mod

    for attr in ("declared_name", "EXPECTING_NAME", "anchor_operator_name"):
        assert not hasattr(proxy_mod, attr), attr


FULL_HOST = {
    "user": "alice",
    "hostname": "workstation-01",
    "os": "Fedora Linux 44",
    "desktop": "KDE",
    "session": "wayland",
    "cpu": "Test CPU 9000X",
    "ram_gb": 32.0,
}
SPEC_TOKENS = ("Fedora", "Test CPU 9000X", "32 GB", "KDE", "wayland")


def test_session_ledger_host_telemetry_override_is_per_session_and_reset():
    ledger = SessionLedger()
    assert ledger.allow_host_telemetry("a") is False
    ledger.set_allow_host_telemetry("a", True)
    assert ledger.allow_host_telemetry("a") is True
    assert ledger.allow_host_telemetry("b") is False
    ledger.set_allow_host_telemetry("a", False)
    assert ledger.allow_host_telemetry("a") is False
    ledger.set_allow_host_telemetry("a", True)
    ledger.reset("a")
    assert ledger.allow_host_telemetry("a") is False


def test_upstream_failure_masks_url_credentials_in_response_and_log(tmp_path, caplog):
    import logging

    from strand.logging import LOGGER_NAME

    def upstream(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach http://user:hunter2@up.test/v1 ({request.url})", request=request)

    async def scenario():
        async with proxy_client(tmp_path / "m.db", upstream) as (client, _):
            return await client.post(
                "/v1/chat/completions", json={"messages": [{"role": "user", "content": "Marcus"}]}
            )

    parent = logging.getLogger(LOGGER_NAME)
    parent.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
            response = run(scenario())
    finally:
        parent.removeHandler(caplog.handler)
    assert response.status_code == 502
    assert "hunter2" not in response.text and "hunter2" not in caplog.text
    assert "user:********@up.test" in response.json()["error"]["message"]


GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai"


def _post_with_search(tmp_path, tools_enabled=True, body_extra=None, **config_kwargs):
    async def scenario():
        async with proxy_client(tmp_path / "m.db", ok_json, tools_enabled=tools_enabled, **config_kwargs) as (client, seen):
            body = {"messages": [{"role": "user", "content": "hello"}], **(body_extra or {})}
            await client.post("/v1/chat/completions", json=body)
            return seen

    (request,) = run(scenario())
    return body_of(request)


def _tool_names(payload):
    return [t["function"]["name"] for t in payload.get("tools", [])]


def test_web_search_function_tool_added_for_gemini_with_workspace_tools(tmp_path):
    payload = _post_with_search(tmp_path, upstream_url=GEMINI_URL, web_search_enabled=True)
    assert {"web_search", "list_directory", "read_file"} <= set(_tool_names(payload))
    assert "extra_body" not in payload
    assert all("google_search" not in t for t in payload["tools"])


def test_web_search_added_for_every_provider(tmp_path):
    for url in ("https://api.openai.com/v1", "http://127.0.0.1:11434/v1"):
        payload = _post_with_search(tmp_path, upstream_url=url, web_search_enabled=True)
        assert "web_search" in _tool_names(payload)


def test_web_search_disabled_omits_tool(tmp_path):
    payload = _post_with_search(tmp_path, upstream_url=GEMINI_URL, web_search_enabled=False)
    assert "web_search" not in _tool_names(payload)
    assert {"list_directory", "read_file"} <= set(_tool_names(payload))


def test_web_search_alone_when_workspace_tools_disabled(tmp_path):
    client_tool = {"type": "function", "function": {"name": "mine", "parameters": {}}}
    payload = _post_with_search(
        tmp_path, tools_enabled=False, body_extra={"tools": [client_tool]}, web_search_enabled=True
    )
    assert _tool_names(payload) == ["mine", "web_search"]


def test_config_file_toggles_apply_to_subsequent_requests(tmp_path):
    cfg_path = tmp_path / "config.json"

    async def scenario():
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return ok_json(request)

        upstream = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        async with DatabaseManager(tmp_path / "m.db") as db:
            resolver = ContextResolver(db, SessionLedger())
            config = Config(upstream_api_key="sk-test", upstream_url=GEMINI_URL, model_default="test-model")
            app = create_app(config, resolver, upstream, config_path=cfg_path)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://strand") as client:
                body = {"messages": [{"role": "user", "content": "hello"}]}
                await client.post("/v1/chat/completions", json=body)  # no file: boot config
                cfg_path.write_text(json.dumps({"web_search_enabled": True}))
                await client.post("/v1/chat/completions", json=body)
                cfg_path.write_text(json.dumps({"web_search_enabled": False, "tools_enabled": False}))
                await client.post("/v1/chat/completions", json=body)
                cfg_path.write_text("{not json")
                await client.post("/v1/chat/completions", json=body)  # bad file keeps last good
            await upstream.aclose()
        return [body_of(r) for r in seen]

    first, second, third, fourth = run(scenario())
    assert "extra_body" not in first and "web_search" in _tool_names(first)  # default on
    assert "web_search" in _tool_names(second) and "extra_body" not in second
    assert "extra_body" not in third and "tools" not in third
    assert "extra_body" not in fourth and "tools" not in fourth


async def _distill_probe(tmp_path, headers, stream=False, query="Call me Alice, I am the staff engineer on Atlas"):
    """POST one exchange through a real DistillationEngine; return (upstream requests, SLM calls, episodes, entity names)."""
    from strand.distill import DistillationEngine
    from strand.extractors import LLMExtractor

    slm_calls: list[httpx.Request] = []
    seen: list[httpx.Request] = []

    def slm_handler(request: httpx.Request) -> httpx.Response:
        slm_calls.append(request)
        return _model_b_operator(request)

    def upstream_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if stream:
            return httpx.Response(200, stream=httpx.ByteStream(SSE_BODY), headers={"content-type": "text/event-stream"})
        text = "Nice to meet you, Alice. I will remember that you are the staff engineer on the Atlas project."
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": text}}]})

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(upstream_handler))
    slm = httpx.AsyncClient(transport=httpx.MockTransport(slm_handler))
    async with DatabaseManager(tmp_path / "d.db") as db:
        await db.upsert_entity("Marcus", "person", "Staff engineer")
        await db.upsert_entity("Vault", "project", "Secret plans", {"private": True})
        engine = DistillationEngine(db, extractor=LLMExtractor("http://slm.test/v1", "tiny", client=slm))
        app = create_app(Config(model_default="test-model", upstream_url="http://upstream.test/v1"), ContextResolver(db, SessionLedger()), upstream, engine)
        body = {"messages": [{"role": "user", "content": query}], "session_id": "s"}
        if stream:
            body["stream"] = True
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://strand") as client:
            response = await client.post("/v1/chat/completions", json=body, headers=headers)
            assert response.status_code == 200
            await asyncio.gather(*app.state.background_tasks)
        await upstream.aclose()
        await slm.aclose()
        async with db.conn.execute("SELECT COUNT(*) FROM episodes") as cur:
            episodes = (await cur.fetchone())[0]
        async with db.conn.execute("SELECT name FROM entities") as cur:
            names = {r[0] for r in await cur.fetchall()}
    return seen, slm_calls, episodes, names


def _distill_run(tmp_path, monkeypatch, headers, **kwargs):
    import strand.extractors as ex

    monkeypatch.setattr(ex, "get_host_context", lambda: dict(HOST))
    return run(_distill_probe(tmp_path, headers, **kwargs))


def test_distill_false_skips_distillation_but_injects_context(tmp_path, monkeypatch):
    seen, slm_calls, episodes, names = _distill_run(
        tmp_path, monkeypatch, {"X-Strand-Distill": "false"}, query="Marcus: call me Alice, I am the staff engineer on Atlas"
    )
    messages = body_of(seen[0])["messages"]
    assert messages[0]["role"] == "system" and "Marcus (person): Staff engineer" in messages[0]["content"]
    assert slm_calls == [] and episodes == 0
    assert names == {"Marcus", "Vault"}


def test_distill_false_streaming_completes_and_skips_distillation(tmp_path, monkeypatch):
    seen, slm_calls, episodes, names = _distill_run(tmp_path, monkeypatch, {"X-Strand-Distill": "off"}, stream=True)
    assert body_of(seen[0])["stream"] is True
    assert slm_calls == [] and episodes == 0 and names == {"Marcus", "Vault"}


def test_distill_false_does_not_widen_private_egress(tmp_path, monkeypatch):
    query = "Tell me about Vault and how Atlas relates to it"
    (tmp_path / "default").mkdir()
    (tmp_path / "allowed").mkdir()
    seen, *_ = _distill_run(tmp_path / "default", monkeypatch, {"X-Strand-Distill": "0"}, query=query)
    assert "Secret plans" not in json.dumps(body_of(seen[0])["messages"])
    seen, *_ = _distill_run(
        tmp_path / "allowed",
        monkeypatch,
        {"X-Strand-Distill": "0", "X-Strand-Allow-Private": "true"},
        query=query,
    )
    assert "Secret plans" in json.dumps(body_of(seen[0])["messages"])


def test_distill_default_and_true_still_distill(tmp_path, monkeypatch):
    for name, headers in (("absent", {}), ("true", {"X-Strand-Distill": "yes"})):
        (tmp_path / name).mkdir()
        _, slm_calls, episodes, names = _distill_run(tmp_path / name, monkeypatch, headers)
        assert len(slm_calls) == 1 and episodes >= 1 and "Alice" in names


# --- OBS-API-002: default model fallback -------------------------------------------------------


def _chat_models(tmp_path, bodies, **config_kwargs):
    async def scenario():
        async with proxy_client(tmp_path / "m.db", ok_json, **config_kwargs) as (client, seen):
            responses = [await client.post("/v1/chat/completions", json=b) for b in bodies]
            return responses, seen

    return run(scenario())


def test_missing_or_default_model_uses_config_model_default(tmp_path):
    msgs = [{"role": "user", "content": "hello"}]
    bodies = [
        {"messages": msgs},
        {"model": None, "messages": msgs},
        {"model": "  ", "messages": msgs},
        {"model": " Default ", "messages": msgs},
        {"model": "explicit", "messages": msgs},
    ]
    responses, seen = _chat_models(tmp_path, bodies, model_default="  gpt-local  ")
    assert [r.status_code for r in responses] == [200] * 5
    assert [body_of(r)["model"] for r in seen] == ["gpt-local"] * 4 + ["explicit"]


def test_missing_model_without_model_default_returns_400_locally(tmp_path):
    msgs = [{"role": "user", "content": "hello"}]
    responses, seen = _chat_models(
        tmp_path, [{"messages": msgs}, {"model": "default", "messages": msgs}], model_default="  "
    )
    assert [r.status_code for r in responses] == [400, 400]
    assert "model" in responses[0].json()["error"]["message"]
    assert seen == []


# --- OBS-API-003: POST /v1/memory/probe --------------------------------------------------------


async def _probe_seed(db):
    atlas = await db.upsert_entity("Atlas", "project", "Routing engine")
    marcus = await db.upsert_entity("Marcus", "person", "Staff engineer")
    vault = await db.upsert_entity("Vault", "project", "Secret plans", {"private": True})
    await db.upsert_edge(marcus, atlas, "leads")
    await db.upsert_edge(vault, atlas, "feeds")
    return atlas, marcus, vault


@asynccontextmanager
async def _probe_client(tmp_path, **config_kwargs):
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return ok_json(request)

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with DatabaseManager(tmp_path / "p.db") as db:
        await _probe_seed(db)
        resolver = ContextResolver(db, SessionLedger())
        app = create_app(Config(model_default="test-model", upstream_url="http://upstream.test/v1", **config_kwargs), resolver, upstream)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://strand") as client:
            try:
                yield client, seen, db, resolver
            finally:
                await upstream.aclose()


def test_probe_returns_matches_scores_and_edges_without_upstream(tmp_path):
    async def scenario():
        async with _probe_client(tmp_path) as (client, seen, _, _):
            return await client.post("/v1/memory/probe", json={"query": "What does Marcus do on Atlas?"}), seen

    response, seen = run(scenario())
    assert response.status_code == 200
    data = response.json()
    assert data["count"] == len(data["matches"]) == 2
    by_name = {m["name"]: m for m in data["matches"]}
    marcus = by_name["Marcus"]
    assert {"id", "archetype", "summary", "confidence", "score", "edges"} <= set(marcus)
    assert marcus["archetype"] == "person" and marcus["score"] > 0
    assert marcus["edges"] == [{"relation": "leads", "target": "Atlas", "weight": 1.0, "confidence": 1.0}]
    assert by_name["Atlas"]["edges"] == [{"relation": "leads", "source": "Marcus", "weight": 1.0, "confidence": 1.0}]
    assert seen == []


def test_probe_limit_is_clamped(tmp_path):
    async def scenario():
        async with _probe_client(tmp_path) as (client, _, _, _):
            body = {"query": "Marcus and Atlas"}
            one = await client.post("/v1/memory/probe", json={**body, "limit": 0})
            many = await client.post("/v1/memory/probe", json={**body, "limit": 999})
            bad = await client.post("/v1/memory/probe", json={**body, "limit": "x"})
            return one, many, bad

    one, many, bad = run(scenario())
    assert one.json()["count"] == 1 and many.json()["count"] == 2 and bad.status_code == 400


def test_probe_private_excluded_unless_opted_in(tmp_path):
    async def scenario():
        async with _probe_client(tmp_path) as (client, _, _, _):
            body = {"query": "Vault and Atlas"}
            default = await client.post("/v1/memory/probe", json=body)
            falsy = await client.post("/v1/memory/probe", json=body, headers={"X-Strand-Allow-Private": "1"})
            allowed = await client.post("/v1/memory/probe", json=body, headers={"X-Strand-Allow-Private": " TRUE "})
            return default, falsy, allowed

    default, falsy, allowed = run(scenario())
    for response in (default, falsy):
        text = json.dumps(response.json())
        assert "Vault" not in text and "Secret plans" not in text and "feeds" not in text
    names = {m["name"]: m for m in allowed.json()["matches"]}
    assert "Vault" in names and names["Vault"]["edges"][0]["relation"] == "feeds"
    assert all(e["relation"] != "feeds" for e in default.json()["matches"][0]["edges"])


def test_probe_is_read_only_for_ledger_and_access_counts(tmp_path):
    async def counts(db):
        async with db.conn.execute("SELECT SUM(access_count), COUNT(last_accessed_at) FROM entities") as cur:
            ents = tuple(await cur.fetchone())
        async with db.conn.execute("SELECT SUM(access_count), COUNT(last_accessed_at) FROM edges") as cur:
            return ents, tuple(await cur.fetchone())

    async def scenario():
        async with _probe_client(tmp_path) as (client, seen, db, resolver):
            before = await counts(db)
            for _ in range(3):
                assert (await client.post("/v1/memory/probe", json={"query": "Marcus Atlas"})).status_code == 200
            after = await counts(db)
            assert before == after and before[0][0] == 0
            assert resolver.ledger.replay_context("default", "") == []
            chat = await client.post(
                "/v1/chat/completions",
                json={"model": "m", "messages": [{"role": "user", "content": "Tell me about Marcus"}]},
            )
            assert chat.status_code == 200
            return seen

    (request,) = run(scenario())
    system = body_of(request)["messages"][0]
    assert system["role"] == "system" and "Marcus (person): Staff engineer" in system["content"]


def test_probe_rejects_bad_requests(tmp_path):
    async def scenario():
        async with _probe_client(tmp_path) as (client, seen, _, _):
            js = {"Content-Type": "application/json"}
            results = {
                "415": await client.post("/v1/memory/probe", content=b'{"query":"Marcus"}', headers={"Content-Type": "text/plain"}),
                "missing": await client.post("/v1/memory/probe", json={}),
                "blank": await client.post("/v1/memory/probe", json={"query": "   "}),
                "nonstring": await client.post("/v1/memory/probe", json={"query": 5}),
                "list": await client.post("/v1/memory/probe", json=[1]),
                "badjson": await client.post("/v1/memory/probe", content=b"{nope", headers=js),
                "big": await client.post("/v1/memory/probe", json={"query": "x" * (64 * 1024 + 1)}),
            }
            return results, seen

    results, seen = run(scenario())
    codes = {k: r.status_code for k, r in results.items()}
    assert codes == {"415": 415, "missing": 400, "blank": 400, "nonstring": 400, "list": 400, "badjson": 400, "big": 413}
    assert seen == []


def test_probe_enforces_api_key(tmp_path):
    async def scenario():
        async with _probe_client(tmp_path, api_key="secret") as (client, _, _, _):
            body = {"query": "Marcus"}
            none = await client.post("/v1/memory/probe", json=body)
            wrong = await client.post("/v1/memory/probe", json=body, headers={"Authorization": "Bearer nope"})
            good = await client.post("/v1/memory/probe", json=body, headers={"Authorization": "Bearer secret"})
            return none, wrong, good

    none, wrong, good = run(scenario())
    assert (none.status_code, wrong.status_code, good.status_code) == (401, 401, 200)


def test_probe_internal_error_does_not_leak(tmp_path):
    async def scenario():
        async with _probe_client(tmp_path) as (client, _, _, resolver):
            async def boom(*_a, **_k):
                raise RuntimeError("sqlite3.OperationalError: no such table secret_tbl")

            resolver.probe = boom
            return await client.post("/v1/memory/probe", json={"query": "Marcus"})

    response = run(scenario())
    assert response.status_code == 500
    assert "sqlite" not in response.text and "secret_tbl" not in response.text


# --- OBS-RES-001: multi-word / alphanumeric names through POST /v1/memory/probe -----------------


async def _keychron_seed(db, private: bool = False):
    meta = {"private": True} if private else None
    k2 = await db.upsert_entity("Keychron K2 Pro", "system", "Keyboard", meta, origin="model_inferred", confidence=0.6)
    q1 = await db.upsert_entity("Keychron Q1 Max", "system", "Keyboard", meta, origin="model_inferred", confidence=0.6)
    alice = await db.upsert_entity("Alice", "person", "Operator")
    await db.upsert_edge(alice, k2, "considers", origin="model_inferred", confidence=0.6)
    await db.upsert_edge(alice, q1, "recommends", origin="model_inferred", confidence=0.6)
    for noise in ("Pro Audio", "Pro Tools", "Pro Mode", "Pro Gear", "Max Power"):
        await db.upsert_entity(noise, "concept", "noise")


def test_probe_endpoint_resolves_keychron_names_standalone_and_in_sentences(tmp_path):
    queries = (
        "Keychron K2 Pro",
        "Firmware update fixes Bluetooth wake latency on the Keychron K2 Pro.",
        "Keychron just released a new QMK/VIA firmware update fixing Bluetooth wake latency on the Q1 Max and K2 Pro.",
    )

    async def scenario():
        async with _probe_client(tmp_path) as (client, seen, db, _):
            await _keychron_seed(db)
            return [(await client.post("/v1/memory/probe", json={"query": q})).json() for q in queries], seen

    (standalone, firmware, both), seen = run(scenario())
    assert standalone["matches"][0]["name"] == "Keychron K2 Pro"
    assert standalone["matches"][0]["edges"] == [
        {"relation": "considers", "source": "Alice", "weight": 1.0, "confidence": 0.6}
    ]
    assert firmware["matches"][0]["name"] == "Keychron K2 Pro"
    names = [m["name"] for m in both["matches"]]
    assert names[:2] == ["Keychron K2 Pro", "Keychron Q1 Max"] and both["count"] == len(names)
    assert seen == []


def test_probe_endpoint_keeps_private_keychron_hidden_unless_allowed(tmp_path):
    async def scenario():
        async with _probe_client(tmp_path) as (client, _, db, _):
            await _keychron_seed(db, private=True)
            body = {"query": "Firmware update fixes Bluetooth wake latency on the Keychron K2 Pro."}
            default = await client.post("/v1/memory/probe", json=body)
            allowed = await client.post("/v1/memory/probe", json=body, headers={"X-Strand-Allow-Private": "true"})
            return default.json(), allowed.json()

    default, allowed = run(scenario())
    assert not any("Keychron" in m["name"] for m in default["matches"])
    assert allowed["matches"][0]["name"] == "Keychron K2 Pro"


# --- OBS-API-004: GET /v1/memory/entities & /v1/memory/stats -----------------------------------


async def _graph_seed(db):
    """On top of the probe seed: Atlas(project) Marcus(person) Vault(private)."""
    nova = await db.upsert_entity("Nova", "Project", "Second project", confidence=0.5)
    style = await db.upsert_entity("Terse", "preference", "Likes terse answers", confidence=0.9)
    marcus, vault = await db._resolve_entity_id("Marcus"), await db._resolve_entity_id("Vault")
    await db.upsert_edge(marcus, nova, "reviews")
    await db.upsert_edge(marcus, style, "likes")
    await db.deprecate_edge("Marcus", "Terse", "likes")
    await db.upsert_edge(vault, nova, "feeds")
    await db.record_episode("s1", "Something happened")
    await db.record_episode("s1", "Another thing")
    for name, ts in (("Atlas", "2026-01-01 00:00:00"), ("Marcus", "2026-01-03 00:00:00"),
                     ("Nova", "2026-01-02 00:00:00"), ("Terse", "2026-01-04 00:00:00")):
        await db.conn.execute("UPDATE entities SET updated_at = ? WHERE name = ?", (ts, name))
    await db.conn.commit()
    return nova, style


@asynccontextmanager
async def _graph_client(tmp_path, **config_kwargs):
    async with _probe_client(tmp_path, **config_kwargs) as (client, seen, db, resolver):
        await _graph_seed(db)
        yield client, seen, db, resolver


def _get(path, **kw):
    async def scenario():
        async with _graph_client(kw.pop("tmp_path"), **kw.pop("config", {})) as (client, _, _, _):
            return await client.get(path, **kw)

    return run(scenario())


def test_entities_default_listing_excludes_private_and_counts_edges(tmp_path):
    response = _get("/v1/memory/entities", tmp_path=tmp_path)
    assert response.status_code == 200
    data = response.json()
    assert [e["name"] for e in data["entities"]] == ["Terse", "Marcus", "Nova", "Atlas"]
    assert data["count"] == 4 and data["total"] == 4
    by_name = {e["name"]: e for e in data["entities"]}
    assert set(by_name["Atlas"]) == {
        "id", "name", "archetype", "summary", "confidence", "origin", "updated_at", "edge_count"
    }
    # Marcus: leads Atlas + reviews Nova (likes Terse is deprecated)
    assert by_name["Marcus"]["edge_count"] == 2
    assert by_name["Atlas"]["edge_count"] == 1  # Vault->Atlas hidden
    assert by_name["Nova"]["edge_count"] == 1  # Vault->Nova hidden
    assert by_name["Terse"]["edge_count"] == 0
    assert "Vault" not in json.dumps(data) and "feeds" not in json.dumps(data)


def test_entities_private_revealed_only_with_header(tmp_path):
    async def scenario():
        async with _graph_client(tmp_path) as (client, _, _, _):
            return (
                (await client.get("/v1/memory/entities", headers={"X-Strand-Allow-Private": "true"})).json(),
                (await client.get("/v1/memory/entities", headers={"X-Strand-Allow-Private": "1"})).json(),
            )

    allowed, falsy = run(scenario())
    by_name = {e["name"]: e for e in allowed["entities"]}
    assert allowed["total"] == 5 and "Vault" in by_name
    assert by_name["Atlas"]["edge_count"] == 2 and by_name["Nova"]["edge_count"] == 2
    assert by_name["Vault"]["edge_count"] == 2
    assert falsy["total"] == 4


def test_entities_filters_sort_and_pagination(tmp_path):
    async def scenario():
        async with _graph_client(tmp_path) as (client, _, _, _):
            g = client.get
            return {
                "arch": (await g("/v1/memory/entities", params={"archetype": "PROJECT"})).json(),
                "blank": (await g("/v1/memory/entities", params={"archetype": "  "})).json(),
                "conf": (await g("/v1/memory/entities", params={"min_confidence": "0.9"})).json(),
                "s_conf": (await g("/v1/memory/entities", params={"sort": "Confidence"})).json(),
                "s_name": (await g("/v1/memory/entities", params={"sort": "name"})).json(),
                "s_upd": (await g("/v1/memory/entities", params={"sort": "updated"})).json(),
                "page": (await g("/v1/memory/entities", params={"sort": "name", "limit": 2, "offset": 1})).json(),
                "past": (await g("/v1/memory/entities", params={"offset": 50})).json(),
                "clamp0": (await g("/v1/memory/entities", params={"limit": 0})).json(),
                "clamp_hi": (await g("/v1/memory/entities", params={"limit": 999})).json(),
            }

    r = run(scenario())
    assert sorted(e["name"] for e in r["arch"]["entities"]) == ["Atlas", "Nova"] and r["arch"]["total"] == 2
    assert r["blank"]["total"] == 4
    assert sorted(e["name"] for e in r["conf"]["entities"]) == ["Atlas", "Marcus", "Terse"]
    assert [e["name"] for e in r["s_conf"]["entities"]] == ["Marcus", "Atlas", "Terse", "Nova"]
    assert [e["name"] for e in r["s_name"]["entities"]] == ["Atlas", "Marcus", "Nova", "Terse"]
    assert [e["name"] for e in r["s_upd"]["entities"]] == ["Terse", "Marcus", "Nova", "Atlas"]
    assert [e["name"] for e in r["page"]["entities"]] == ["Marcus", "Nova"]
    assert r["page"]["count"] == 2 and r["page"]["total"] == 4
    assert r["past"]["count"] == 0 and r["past"]["total"] == 4
    assert r["clamp0"]["count"] == 1 and r["clamp_hi"]["count"] == 4


def test_entities_invalid_params_return_400(tmp_path):
    async def scenario():
        async with _graph_client(tmp_path) as (client, _, _, _):
            bad = [
                {"min_confidence": "nan"}, {"min_confidence": "inf"}, {"min_confidence": "1.5"},
                {"min_confidence": "-0.1"}, {"min_confidence": "x"}, {"offset": "-1"}, {"offset": "x"},
                {"sort": "invalid"}, {"limit": "abc"}, {"limit": "1.5"},
            ]
            return [(await client.get("/v1/memory/entities", params=p)).status_code for p in bad]

    assert run(scenario()) == [400] * 10


def test_stats_counts_and_privacy(tmp_path):
    async def scenario():
        async with _graph_client(tmp_path) as (client, _, _, _):
            return (
                await client.get("/v1/memory/stats"),
                await client.get("/v1/memory/stats", headers={"X-Strand-Allow-Private": "true"}),
            )

    default, allowed = run(scenario())
    assert default.status_code == 200
    assert default.json() == {
        "entities": 4,
        "edges": 2,
        "episodes": 2,
        "by_archetype": {"Project": 1, "person": 1, "preference": 1, "project": 1},
    }
    assert allowed.json() == {
        "entities": 5,
        "edges": 4,
        "episodes": 2,
        "by_archetype": {"Project": 1, "person": 1, "preference": 1, "project": 2},
    }


def test_stats_empty_graph(tmp_path):
    async def scenario():
        async with DatabaseManager(tmp_path / "e.db") as db:
            app = create_app(Config(model_default="m"), ContextResolver(db, SessionLedger()), httpx.AsyncClient())
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://strand") as c:
                return (await c.get("/v1/memory/stats")).json(), (await c.get("/v1/memory/entities")).json()

    stats, listing = run(scenario())
    assert stats == {"entities": 0, "edges": 0, "episodes": 0, "by_archetype": {}}
    assert listing == {"entities": [], "count": 0, "total": 0}


def test_graph_endpoints_require_bearer_when_api_key_set(tmp_path):
    async def scenario():
        async with _graph_client(tmp_path, api_key="secret") as (client, _, _, _):
            out = []
            for path in ("/v1/memory/entities", "/v1/memory/stats"):
                out.append((await client.get(path)).status_code)
                out.append((await client.get(path, headers={"Authorization": "Bearer wrong"})).status_code)
                out.append((await client.get(path, headers={"Authorization": "Bearer secret"})).status_code)
            return out

    assert run(scenario()) == [401, 401, 200, 401, 401, 200]


def test_graph_endpoints_are_read_only_and_leak_nothing_on_error(tmp_path):
    async def snapshot(db):
        async with db.conn.execute(
            "SELECT SUM(access_count), COUNT(last_accessed_at) FROM entities"
        ) as cur:
            ents = tuple(await cur.fetchone())
        async with db.conn.execute("SELECT SUM(access_count), COUNT(last_accessed_at) FROM edges") as cur:
            return ents, tuple(await cur.fetchone())

    async def scenario():
        async with _graph_client(tmp_path) as (client, seen, db, resolver):
            before = await snapshot(db)
            for _ in range(3):
                assert (await client.get("/v1/memory/entities")).status_code == 200
                assert (await client.get("/v1/memory/stats")).status_code == 200
            assert await snapshot(db) == before and before[0][0] == 0
            assert resolver.ledger.seen_entity_ids("s") == set() if hasattr(resolver.ledger, "seen_entity_ids") else True

            async def boom(*_a, **_k):
                raise RuntimeError(f"sqlite at {tmp_path}/p.db exploded")

            resolver.db.list_entities = boom
            resolver.db.graph_stats = boom
            return [await client.get("/v1/memory/entities"), await client.get("/v1/memory/stats"), seen]

    a, b, seen = run(scenario())
    for response in (a, b):
        assert response.status_code == 500
        assert "exploded" not in response.text and "p.db" not in response.text and "Traceback" not in response.text
    assert seen == []


# --- OBS-API-005: GET /v1/memory/episodes ------------------------------------------------------


async def _episode_seed(db):
    """Five episodes (oldest first): e1 Atlas, e2 Marcus+Atlas, e3 Vault (private), e4 none, e5 Marcus."""
    atlas, marcus, vault = [await db._resolve_entity_id(n) for n in ("Atlas", "Marcus", "Vault")]
    await db.conn.execute("UPDATE entities SET metadata = ? WHERE id = ?", ('{"aliases": ["Mark"]}', marcus))
    ids = [
        await db.record_episode("s1", "Atlas routing kickoff", [atlas]),
        await db.record_episode("s1", "Marcus reviewed ATLAS plans", [marcus, atlas]),
        await db.record_episode("s2", "Vault secret meeting", [vault, atlas]),
        await db.record_episode("s2", "General chatter", []),
        await db.record_episode("s3", "Marcus lunch", [marcus]),
    ]
    now = time.time()
    for n, eid in enumerate(ids):  # e1 = 10 days old ... e5 = 6 days old
        await db.conn.execute("UPDATE episodes SET timestamp = ? WHERE id = ?", (now - (10 - n) * 86400.0, eid))
    await db.conn.execute("UPDATE episodes SET compacted_at = CURRENT_TIMESTAMP WHERE id = ?", (ids[0],))
    await db.conn.commit()
    return ids, atlas, marcus


@asynccontextmanager
async def _episode_client(tmp_path, **config_kwargs):
    async with _probe_client(tmp_path, **config_kwargs) as (client, seen, db, resolver):
        ids, atlas, marcus = await _episode_seed(db)
        yield client, seen, db, resolver, ids, atlas, marcus


def test_episodes_default_listing_newest_first_and_hides_private(tmp_path):
    async def scenario():
        async with _episode_client(tmp_path) as (client, seen, _, _, ids, atlas, marcus):
            return await client.get("/v1/memory/episodes"), seen, ids, atlas, marcus

    response, seen, ids, atlas, marcus = run(scenario())
    assert response.status_code == 200
    data = response.json()
    assert [e["id"] for e in data["episodes"]] == [ids[4], ids[3], ids[1], ids[0]]
    assert data["count"] == 4 and data["total"] == 4
    by_id = {e["id"]: e for e in data["episodes"]}
    first = by_id[ids[0]]
    assert set(first) == {"id", "timestamp", "created_at", "session_id", "narrative", "entities", "compacted"}
    assert isinstance(first["timestamp"], float) and len(first["created_at"]) == 19
    assert first["compacted"] is True and by_id[ids[1]]["compacted"] is False
    assert first["entities"] == [{"id": atlas, "name": "Atlas", "archetype": "project"}]
    assert [x["id"] for x in by_id[ids[1]]["entities"]] == [marcus, atlas]
    assert by_id[ids[3]]["entities"] == []
    assert "Vault" not in response.text and seen == []


def test_episodes_private_revealed_only_with_header(tmp_path):
    async def scenario():
        async with _episode_client(tmp_path) as (client, _, _, _, ids, *_):
            h = {"X-Strand-Allow-Private": "true"}
            return (await client.get("/v1/memory/episodes", headers=h)).json(), (
                await client.get("/v1/memory/episodes", headers={"X-Strand-Allow-Private": "1"})
            ).json(), ids

    allowed, falsy, ids = run(scenario())
    assert allowed["total"] == 5 and ids[2] in [e["id"] for e in allowed["episodes"]]
    assert "Vault" in json.dumps(allowed)
    assert falsy["total"] == 4


def test_episodes_query_entity_since_and_pagination(tmp_path):
    async def scenario():
        async with _episode_client(tmp_path) as (client, _, _, _, ids, atlas, marcus):
            g = client.get
            u = "/v1/memory/episodes"
            return ids, atlas, {
                "q": (await g(u, params={"query": "  atlas "})).json(),
                "q_blank": (await g(u, params={"query": "   "})).json(),
                "q_private": (await g(u, params={"query": "vault"})).json(),
                "name": (await g(u, params={"entity": "MARCUS"})).json(),
                "alias": (await g(u, params={"entity": "mark"})).json(),
                "id": (await g(u, params={"entity": str(atlas)})).json(),
                "none": (await g(u, params={"entity": "Nobody"})).json(),
                "vault": (await g(u, params={"entity": "Vault"})).json(),
                "since": (await g(u, params={"since_days": "7.5"})).json(),
                "since_frac": (await g(u, params={"since_days": "0.5"})).json(),
                "combo": (await g(u, params={"entity": "Marcus", "query": "lunch"})).json(),
                "page": (await g(u, params={"limit": 2, "offset": 1})).json(),
                "past": (await g(u, params={"offset": 50})).json(),
                "clamp0": (await g(u, params={"limit": 0})).json(),
                "clamp_hi": (await g(u, params={"limit": 999})).json(),
            }

    ids, atlas, r = run(scenario())

    def got(key):
        return [e["id"] for e in r[key]["episodes"]]

    assert got("q") == [ids[1], ids[0]] and r["q_blank"]["total"] == 4
    assert r["q_private"]["total"] == 0
    assert got("name") == [ids[4], ids[1]] and got("alias") == [ids[4], ids[1]]
    assert got("id") == [ids[1], ids[0]]  # private episode e3 also links Atlas but stays hidden
    assert r["none"]["total"] == 0 and r["vault"]["total"] == 0
    assert got("since") == [ids[4], ids[3]] and r["since_frac"]["total"] == 0
    assert got("combo") == [ids[4]]
    assert got("page") == [ids[3], ids[1]] and r["page"]["count"] == 2 and r["page"]["total"] == 4
    assert r["past"]["count"] == 0 and r["past"]["total"] == 4
    assert r["clamp0"]["count"] == 1 and r["clamp_hi"]["count"] == 4


def test_episodes_entity_filter_never_matches_private_link_in_visible_episode(tmp_path):
    async def scenario():
        async with _episode_client(tmp_path) as (client, _, db, _, ids, atlas, _m):
            vault = await db._resolve_entity_id("Vault")
            h = {"X-Strand-Allow-Private": "true"}
            return ids, (await client.get("/v1/memory/episodes", params={"entity": str(vault)}, headers=h)).json()

    ids, data = run(scenario())
    assert [e["id"] for e in data["episodes"]] == [ids[2]]


def test_episodes_malformed_extracted_entities_fail_closed(tmp_path):
    async def scenario():
        async with _episode_client(tmp_path) as (client, _, db, _, ids, *_):
            await db.conn.execute("UPDATE episodes SET extracted_entities = 'not json' WHERE id = ?", (ids[3],))
            await db.conn.commit()
            return ids, (await client.get("/v1/memory/episodes")).json(), (
                await client.get("/v1/memory/episodes", headers={"X-Strand-Allow-Private": "true"})
            ).json()

    ids, default, allowed = run(scenario())
    assert ids[3] not in [e["id"] for e in default["episodes"]]
    assert ids[3] in [e["id"] for e in allowed["episodes"]]
    assert [e for e in allowed["episodes"] if e["id"] == ids[3]][0]["entities"] == []


def test_episodes_invalid_params_return_400(tmp_path):
    async def scenario():
        async with _episode_client(tmp_path) as (client, *_):
            bad = [
                {"since_days": "0"}, {"since_days": "-1"}, {"since_days": "nan"}, {"since_days": "inf"},
                {"since_days": "x"}, {"offset": "-1"}, {"offset": "x"}, {"limit": "abc"}, {"limit": "1.5"},
            ]
            return [(await client.get("/v1/memory/episodes", params=p)).status_code for p in bad]

    assert run(scenario()) == [400] * 9


def test_episodes_require_bearer_when_api_key_set(tmp_path):
    async def scenario():
        async with _episode_client(tmp_path, api_key="secret") as (client, *_):
            path = "/v1/memory/episodes"
            return [
                (await client.get(path)).status_code,
                (await client.get(path, headers={"Authorization": "Bearer wrong"})).status_code,
                (await client.get(path, headers={"Authorization": "Bearer secret"})).status_code,
            ]

    assert run(scenario()) == [401, 401, 200]


def test_episodes_are_read_only_and_leak_nothing_on_error(tmp_path):
    async def snapshot(db):
        async with db.conn.execute(
            "SELECT (SELECT SUM(access_count) FROM entities), (SELECT COUNT(last_accessed_at) FROM entities), "
            "(SELECT SUM(access_count) FROM edges), (SELECT COUNT(last_accessed_at) FROM edges), "
            "(SELECT COUNT(*) FROM episodes), (SELECT COUNT(compacted_at) FROM episodes)"
        ) as cur:
            return tuple(await cur.fetchone())

    async def scenario():
        async with _episode_client(tmp_path) as (client, seen, db, resolver, *_):
            before = await snapshot(db)
            for _ in range(3):
                assert (await client.get("/v1/memory/episodes", params={"entity": "Marcus"})).status_code == 200
            assert await snapshot(db) == before and before[0] == 0
            assert len(resolver.ledger) == 0

            async def boom(*_a, **_k):
                raise RuntimeError(f"sqlite at {tmp_path}/p.db exploded")

            resolver.db.list_episodes = boom
            return await client.get("/v1/memory/episodes"), seen

    response, seen = run(scenario())
    assert response.status_code == 500 and response.json()["error"]["type"] == "episodes_error"
    assert "exploded" not in response.text and "p.db" not in response.text and "Traceback" not in response.text
    assert seen == []
