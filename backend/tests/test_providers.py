import asyncio
import json
import threading

import httpx
import pytest

import roleradar.scrapers
from mock_llm.server import (
    MockLLM,
    anthropic_response,
    chat_response,
    chat_tool_call,
    responses_message,
    responses_response,
)
from roleradar.ai.jsonutil import extract_json, schema_errors
from roleradar.ai.providers import ProviderConfig, ProviderError, build_provider, common
from roleradar.ai.providers.common import (
    DEFAULT_RETRY_AFTER_S,
    MAX_RETRY_WAIT_S,
    REPAIR_PROMPT,
    ProviderFatalError,
    ProviderHTTPError,
    check_response,
    json_instructions,
)
from roleradar.ai.tools import build_tools
from roleradar.schemas import AppSettingsOut
from roleradar.scrapers.base import ProbeResult

SCHEMA = {
    "type": "object",
    "properties": {"score": {"type": "integer"}, "label": {"type": "string"}},
    "required": ["score", "label"],
}
SYSTEM = "You score things."
USER = "Score this."
FULL_SYSTEM = f"{SYSTEM}\n\n{json_instructions(SCHEMA)}"
AGENT_SYSTEM = "You discover jobs."
AGENT_USER = "Find a board for Acme."


@pytest.fixture(scope="module")
def llm_server():
    with MockLLM.running() as server:
        yield server


@pytest.fixture
def llm(llm_server):
    llm_server.reset()
    return llm_server


class FakeConnector:
    probes: list[str] = []

    async def probe(self, client, slug):
        self.probes.append(slug)
        return ProbeResult(ok=True, job_count=42, message="board found")


@pytest.fixture
def fake_connector(monkeypatch):
    connector = FakeConnector()
    connector.probes = []
    requested: list[str] = []

    def get_connector(ats_type):
        requested.append(ats_type)
        return connector

    monkeypatch.setattr(roleradar.scrapers, "get_connector", get_connector)
    connector.requested = requested
    return connector


def make(type_: str, base_url: str, **kw) -> object:
    return build_provider(
        ProviderConfig(type=type_, model=kw.pop("model", "test-model"), base_url=base_url, **kw)
    )


async def run_agent_with_probe(provider):
    async with httpx.AsyncClient() as client:
        tools = build_tools(client, AppSettingsOut())
        return await provider.run_agent(AGENT_SYSTEM, AGENT_USER, tools)


# ---------------------------------------------------------------- local (OpenAI-compatible)


async def test_local_complete_json_exact_request(llm):
    llm.queue("POST", "/v1/chat/completions", chat_response('{"score": 7, "label": "ok"}'))
    provider = make("local", f"{llm.url}/v1", api_key="sk-local")

    assert await provider.complete_json(SYSTEM, USER, SCHEMA) == {"score": 7, "label": "ok"}

    req = llm.last()
    assert (req.method, req.path) == ("POST", "/v1/chat/completions")
    assert req.headers["authorization"] == "Bearer sk-local"
    assert req.json == {
        "model": "test-model",
        "messages": [{"role": "system", "content": FULL_SYSTEM}, {"role": "user", "content": USER}],
        "response_format": {"type": "json_object"},
    }


async def test_local_without_key_sends_no_auth_and_json_schema_mode(llm):
    llm.queue("POST", "/v1/chat/completions", chat_response('{"score": 1, "label": "x"}'))
    provider = make("local", f"{llm.url}/v1", extra={"json_mode": "json_schema"})
    await provider.complete_json(SYSTEM, USER, SCHEMA)
    req = llm.last()
    assert "authorization" not in req.headers
    assert req.json["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "result", "schema": SCHEMA},
    }


async def test_local_falls_back_when_response_format_unsupported(llm):
    llm.queue("POST", "/v1/chat/completions", {"error": "response_format not supported"}, status=400)
    llm.queue("POST", "/v1/chat/completions", chat_response('{"score": 3, "label": "y"}'))
    provider = make("local", f"{llm.url}/v1")
    assert await provider.complete_json(SYSTEM, USER, SCHEMA) == {"score": 3, "label": "y"}
    first, second = llm.requests
    assert "response_format" in first.json and "response_format" not in second.json
    assert second.json["messages"] == first.json["messages"]


async def test_local_tool_loop_calls_probe_then_answers(llm, fake_connector):
    llm.queue(
        "POST",
        "/v1/chat/completions",
        chat_response(
            None, [chat_tool_call("call_1", "probe_ats_board", {"provider": "greenhouse", "slug": "acme"})]
        ),
    )
    llm.queue("POST", "/v1/chat/completions", chat_response("Acme is on greenhouse/acme with 42 jobs."))
    provider = make("local", f"{llm.url}/v1")

    result = await run_agent_with_probe(provider)

    assert result.text == "Acme is on greenhouse/acme with 42 jobs."
    assert fake_connector.requested == ["greenhouse"] and fake_connector.probes == ["acme"]
    first, second = llm.requests
    assert [t["function"]["name"] for t in first.json["tools"]] == [
        "probe_ats_board",
        "fetch_page",
        "query_hn_jobs",
    ]
    assert first.json["tools"][0]["type"] == "function"
    assert "tool_choice" not in first.json
    assert first.json["messages"] == [
        {"role": "system", "content": AGENT_SYSTEM},
        {"role": "user", "content": AGENT_USER},
    ]
    assistant, tool_msg = second.json["messages"][2:]
    assert assistant["role"] == "assistant" and assistant["tool_calls"][0]["id"] == "call_1"
    assert tool_msg["role"] == "tool" and tool_msg["tool_call_id"] == "call_1"
    assert json.loads(tool_msg["content"]) == {
        "provider": "greenhouse",
        "slug": "acme",
        "ok": True,
        "job_count": 42,
        "message": "board found",
    }
    assert result.tool_calls[0]["name"] == "probe_ats_board"
    assert result.tool_calls[0]["arguments"] == {"provider": "greenhouse", "slug": "acme"}


async def test_tool_loop_forces_final_answer_on_last_step(llm):
    call = chat_response(None, [chat_tool_call("c", "nope", {})])
    llm.queue("POST", "/v1/chat/completions", call)
    llm.queue("POST", "/v1/chat/completions", chat_response("final"))
    provider = make("local", f"{llm.url}/v1")
    from roleradar.ai.providers.base import Tool

    async def noop() -> str:
        return "x"

    result = await provider.run_agent("s", "u", [Tool("noop", "d", {"type": "object"}, noop)], max_steps=2)
    assert result.text == "final"
    assert llm.requests[1].json["tool_choice"] == "none"
    assert llm.requests[1].json["messages"][-1]["content"] == "error: unknown tool 'nope'"


async def test_local_test_connection(llm):
    provider = make("local", f"{llm.url}/v1")
    llm.queue("GET", "/v1/models", {"data": [{"id": "other"}, {"id": "test-model"}]})
    ok = await provider.test_connection()
    assert ok.ok and ok.model_available
    assert llm.last().path == "/v1/models"

    llm.queue("GET", "/v1/models", {"data": [{"id": "other"}]})
    missing = await provider.test_connection()
    assert not missing.ok and missing.model_available is False and "test-model" in missing.message

    llm.queue("GET", "/v1/models", {"error": "boom"}, status=500)
    assert not (await provider.test_connection()).ok


async def test_unreachable_server_fails_test_connection():
    provider = make("local", "http://127.0.0.1:9/v1", timeout_s=5)
    result = await provider.test_connection()
    assert not result.ok and "Connect" in result.message


# ---------------------------------------------------------------- OpenRouter


async def test_openrouter_online_suffix_and_headers(llm):
    llm.queue(
        "POST",
        "/api/v1/chat/completions",
        chat_response(
            "done",
            annotations=[{"type": "url_citation", "url_citation": {"url": "https://jobs.example.com/1"}}],
        ),
    )
    provider = make(
        "openrouter", f"{llm.url}/api/v1", api_key="or-key", web_search=True, model="openai/gpt-4o"
    )
    result = await provider.run_agent(AGENT_SYSTEM, AGENT_USER, [])
    req = llm.last()
    assert req.path == "/api/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer or-key"
    assert req.headers["x-title"] == "RoleRadar"
    assert req.headers["http-referer"].startswith("https://")
    assert req.json == {
        "model": "openai/gpt-4o:online",
        "messages": [{"role": "system", "content": AGENT_SYSTEM}, {"role": "user", "content": AGENT_USER}],
    }
    assert result.citations == ["https://jobs.example.com/1"]


async def test_openrouter_plugin_mode_and_no_web_search(llm):
    for _ in range(3):
        llm.queue("POST", "/api/v1/chat/completions", chat_response('{"score": 1, "label": "a"}'))
    plugin = make(
        "openrouter", f"{llm.url}/api/v1", api_key="k", web_search=True, extra={"web_mode": "plugin"}
    )
    await plugin.complete_json(SYSTEM, USER, SCHEMA, web_search=True)
    assert llm.last().json["model"] == "test-model"
    assert llm.last().json["plugins"] == [{"id": "web"}]

    await plugin.complete_json(SYSTEM, USER, SCHEMA)
    assert "plugins" not in llm.last().json

    plain = make("openrouter", f"{llm.url}/api/v1", api_key="k")
    await plain.complete_json(SYSTEM, USER, SCHEMA, web_search=True)
    assert llm.last().json["model"] == "test-model" and "plugins" not in llm.last().json


async def test_openrouter_ranking_uses_bare_model_and_discovery_fallback_uses_online(llm):
    for _ in range(2):
        llm.queue("POST", "/api/v1/chat/completions", chat_response('{"score": 1, "label": "a"}'))
    provider = make("openrouter", f"{llm.url}/api/v1", api_key="k", web_search=True, model="openai/gpt-4o")

    await provider.complete_json(SYSTEM, USER, SCHEMA)
    assert llm.last().json["model"] == "openai/gpt-4o"

    await provider.complete_json(SYSTEM, USER, SCHEMA, web_search=True)
    assert llm.last().json["model"] == "openai/gpt-4o:online"


async def test_openrouter_test_connection_checks_key(llm):
    provider = make("openrouter", f"{llm.url}/api/v1", api_key="bad")
    llm.queue("GET", "/api/v1/models", {"data": [{"id": "test-model"}]})
    llm.queue("GET", "/api/v1/key", {"error": {"message": "invalid key"}}, status=401)
    result = await provider.test_connection()
    assert not result.ok and "401" in result.message
    assert llm.last().headers["authorization"] == "Bearer bad"

    llm.queue("GET", "/api/v1/models", {"data": [{"id": "test-model"}]})
    llm.queue("GET", "/api/v1/key", {"data": {"label": "k"}})
    assert (await provider.test_connection()).ok


# ---------------------------------------------------------------- Venice


@pytest.mark.parametrize(
    ("provider_flag", "requested", "expected"),
    [(True, False, "off"), (True, True, "on"), (False, True, "off"), (False, False, "off")],
)
async def test_venice_complete_json_searches_only_when_flag_and_request_agree(
    llm, provider_flag, requested, expected
):
    llm.queue("POST", "/api/v1/chat/completions", chat_response('{"score": 2, "label": "v"}'))
    provider = make("venice", f"{llm.url}/api/v1", api_key="vn-key", web_search=provider_flag)
    assert await provider.complete_json(SYSTEM, USER, SCHEMA, web_search=requested) == {
        "score": 2,
        "label": "v",
    }
    req = llm.last()
    assert req.path == "/api/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer vn-key"
    assert req.json == {
        "model": "test-model",
        "messages": [{"role": "system", "content": FULL_SYSTEM}, {"role": "user", "content": USER}],
        "venice_parameters": {"enable_web_search": expected},
        "response_format": {"type": "json_object"},
    }


async def test_venice_tool_loop_and_test_connection(llm, fake_connector):
    llm.queue(
        "POST",
        "/api/v1/chat/completions",
        chat_response(None, [chat_tool_call("v1", "probe_ats_board", {"provider": "lever", "slug": "acme"})]),
    )
    llm.queue("POST", "/api/v1/chat/completions", chat_response("lever/acme exists"))
    provider = make("venice", f"{llm.url}/api/v1", api_key="k", web_search=True)
    result = await run_agent_with_probe(provider)
    assert result.text == "lever/acme exists" and fake_connector.probes == ["acme"]
    assert all(r.json["venice_parameters"] == {"enable_web_search": "on"} for r in llm.requests)

    llm.queue("GET", "/api/v1/models", {"data": [{"id": "test-model"}]})
    assert (await provider.test_connection()).ok


# ---------------------------------------------------------------- Anthropic


async def test_anthropic_complete_json_forced_tool(llm):
    llm.queue(
        "POST",
        "/v1/messages",
        anthropic_response(
            [{"type": "tool_use", "id": "t1", "name": "emit_json", "input": {"score": 9, "label": "a"}}],
            "tool_use",
        ),
    )
    provider = make("anthropic", f"{llm.url}/v1", api_key="sk-ant", model="claude-test")
    assert await provider.complete_json(SYSTEM, USER, SCHEMA) == {"score": 9, "label": "a"}
    req = llm.last()
    assert req.path == "/v1/messages"
    assert req.headers["x-api-key"] == "sk-ant"
    assert req.headers["anthropic-version"] == "2023-06-01"
    assert "authorization" not in req.headers
    assert req.json == {
        "model": "claude-test",
        "max_tokens": 4096,
        "system": FULL_SYSTEM,
        "messages": [{"role": "user", "content": USER}],
        "tools": [
            {"name": "emit_json", "description": "Return the final answer as JSON.", "input_schema": SCHEMA}
        ],
        "tool_choice": {"type": "tool", "name": "emit_json"},
    }


async def test_anthropic_tool_loop_with_web_search(llm, fake_connector):
    tool_turn = [
        {"type": "text", "text": "Checking."},
        {
            "type": "tool_use",
            "id": "toolu_1",
            "name": "probe_ats_board",
            "input": {"provider": "ashby", "slug": "acme"},
        },
    ]
    llm.queue("POST", "/v1/messages", anthropic_response(tool_turn, "tool_use"))
    final = [
        {
            "type": "text",
            "text": "Acme uses Ashby.",
            "citations": [{"type": "x", "url": "https://acme.dev/jobs"}],
        }
    ]
    llm.queue("POST", "/v1/messages", anthropic_response(final))
    provider = make("anthropic", f"{llm.url}/v1", api_key="sk-ant", web_search=True)

    result = await run_agent_with_probe(provider)

    assert result.text == "Acme uses Ashby." and result.citations == ["https://acme.dev/jobs"]
    assert fake_connector.requested == ["ashby"]
    first, second = llm.requests
    assert first.json["tools"][0] == {"type": "web_search_20250305", "name": "web_search", "max_uses": 5}
    assert first.json["tools"][1]["name"] == "probe_ats_board" and "input_schema" in first.json["tools"][1]
    assert first.json["system"] == AGENT_SYSTEM and first.json["max_tokens"] == 4096
    assert second.json["messages"][1] == {"role": "assistant", "content": tool_turn}
    tool_result = second.json["messages"][2]
    assert tool_result["role"] == "user"
    assert tool_result["content"][0]["type"] == "tool_result"
    assert tool_result["content"][0]["tool_use_id"] == "toolu_1"
    assert json.loads(tool_result["content"][0]["content"])["job_count"] == 42


async def test_anthropic_without_web_search_has_no_server_tool(llm):
    llm.queue("POST", "/v1/messages", anthropic_response([{"type": "text", "text": "hi"}]))
    provider = make("anthropic", f"{llm.url}/v1", api_key="k")
    await provider.run_agent("s", "u", [])
    assert "tools" not in llm.last().json


async def test_anthropic_test_connection(llm):
    provider = make("anthropic", f"{llm.url}/v1", api_key="k", model="claude-test")
    llm.queue("GET", "/v1/models/claude-test", {"id": "claude-test", "type": "model"})
    ok = await provider.test_connection()
    assert ok.ok and ok.model_available
    assert llm.last().headers["anthropic-version"] == "2023-06-01" and llm.last().headers["x-api-key"] == "k"
    llm.queue("GET", "/v1/models/claude-test", {"error": {"type": "not_found_error"}}, status=404)
    assert (await provider.test_connection()).model_available is False
    llm.queue("GET", "/v1/models/claude-test", {"error": {"type": "authentication_error"}}, status=401)
    bad = await provider.test_connection()
    assert not bad.ok and "401" in bad.message


# ---------------------------------------------------------------- OpenAI


async def test_openai_responses_complete_json(llm):
    llm.queue("POST", "/v1/responses", responses_response([responses_message('{"score": 5, "label": "r"}')]))
    provider = make("openai", f"{llm.url}/v1", api_key="sk-oa", model="gpt-test")
    assert await provider.complete_json(SYSTEM, USER, SCHEMA) == {"score": 5, "label": "r"}
    req = llm.last()
    assert req.path == "/v1/responses" and req.headers["authorization"] == "Bearer sk-oa"
    assert req.json == {
        "model": "gpt-test",
        "instructions": FULL_SYSTEM,
        "input": [{"role": "user", "content": USER}],
        "text": {"format": {"type": "json_schema", "name": "result", "schema": SCHEMA, "strict": False}},
    }


async def test_openai_responses_tool_loop_with_web_search(llm, fake_connector):
    call = {
        "type": "function_call",
        "id": "fc_1",
        "call_id": "call_9",
        "name": "probe_ats_board",
        "arguments": json.dumps({"provider": "greenhouse", "slug": "acme"}),
    }
    llm.queue("POST", "/v1/responses", responses_response([{"type": "web_search_call", "id": "ws_1"}, call]))
    cited = responses_message(
        "Found it.", [{"type": "url_citation", "url": "https://boards.greenhouse.io/acme"}]
    )
    llm.queue("POST", "/v1/responses", responses_response([cited]))
    provider = make("openai", f"{llm.url}/v1", api_key="k", web_search=True)

    result = await run_agent_with_probe(provider)

    assert result.text == "Found it." and result.citations == ["https://boards.greenhouse.io/acme"]
    first, second = llm.requests
    assert first.json["tools"][0] == {"type": "web_search"}
    assert (
        first.json["tools"][1]["type"] == "function" and first.json["tools"][1]["name"] == "probe_ats_board"
    )
    assert first.json["instructions"] == AGENT_SYSTEM
    assert first.json["input"] == [{"role": "user", "content": AGENT_USER}]
    assert second.json["input"][1:3] == [{"type": "web_search_call", "id": "ws_1"}, call]
    output = second.json["input"][3]
    assert output["type"] == "function_call_output" and output["call_id"] == "call_9"
    assert json.loads(output["output"])["ok"] is True


async def test_openai_chat_fallback(llm):
    llm.queue("POST", "/v1/chat/completions", chat_response('{"score": 4, "label": "c"}'))
    provider = make("openai", f"{llm.url}/v1", api_key="k", extra={"api_mode": "chat"})
    assert await provider.complete_json(SYSTEM, USER, SCHEMA) == {"score": 4, "label": "c"}
    req = llm.last()
    assert req.path == "/v1/chat/completions"
    assert req.json["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "result", "schema": SCHEMA},
    }


async def test_openai_test_connection(llm):
    provider = make("openai", f"{llm.url}/v1", api_key="k", model="gpt-test")
    llm.queue("GET", "/v1/models/gpt-test", {"id": "gpt-test"})
    assert (await provider.test_connection()).ok
    assert llm.last().headers["authorization"] == "Bearer k"
    llm.queue("GET", "/v1/models/gpt-test", {"error": {"message": "nope"}}, status=404)
    missing = await provider.test_connection()
    assert not missing.ok and missing.model_available is False


# ---------------------------------------------------------------- JSON robustness + repair


@pytest.mark.parametrize(
    "content",
    [
        'Here you go:\n```json\n{"score": 8, "label": "fenced"}\n```\nThanks!',
        'Sure. {"score": 8, "label": "fenced"} Hope that helps {not json}',
    ],
)
async def test_fenced_and_wrapped_json_is_extracted(llm, content):
    llm.queue("POST", "/v1/chat/completions", chat_response(content))
    provider = make("local", f"{llm.url}/v1")
    assert await provider.complete_json(SYSTEM, USER, SCHEMA) == {"score": 8, "label": "fenced"}
    assert len(llm.requests) == 1


async def test_garbled_json_triggers_one_repair_round_trip(llm):
    llm.queue("POST", "/v1/chat/completions", chat_response('{"score": 8, "label": '))
    llm.queue("POST", "/v1/chat/completions", chat_response('{"score": 8, "label": "fixed"}'))
    provider = make("local", f"{llm.url}/v1")
    assert await provider.complete_json(SYSTEM, USER, SCHEMA) == {"score": 8, "label": "fixed"}
    messages = llm.requests[1].json["messages"]
    assert messages[2] == {"role": "assistant", "content": '{"score": 8, "label": '}
    assert messages[3]["role"] == "user" and messages[3]["content"].startswith(REPAIR_PROMPT.split("(")[0])


async def test_schema_violation_triggers_repair_with_reason(llm):
    llm.queue("POST", "/v1/messages", anthropic_response([{"type": "text", "text": '{"score": "high"}'}]))
    llm.queue(
        "POST",
        "/v1/messages",
        anthropic_response(
            [{"type": "tool_use", "id": "t", "name": "emit_json", "input": {"score": 1, "label": "z"}}]
        ),
    )
    provider = make("anthropic", f"{llm.url}/v1", api_key="k")
    assert await provider.complete_json(SYSTEM, USER, SCHEMA) == {"score": 1, "label": "z"}
    repair = llm.requests[1].json["messages"]
    assert repair[1] == {"role": "assistant", "content": '{"score": "high"}'}
    assert (
        "missing required key 'label'" in repair[2]["content"]
        and "$.score: expected integer" in repair[2]["content"]
    )


async def test_repair_failure_raises(llm):
    llm.queue("POST", "/v1/chat/completions", chat_response("no json here"))
    llm.queue("POST", "/v1/chat/completions", chat_response("still none"))
    provider = make("local", f"{llm.url}/v1")
    with pytest.raises(ProviderError, match="repair"):
        await provider.complete_json(SYSTEM, USER, SCHEMA)


async def test_http_error_surfaces_as_provider_error(llm):
    llm.queue("POST", "/v1/messages", {"error": {"message": "overloaded"}}, status=529)
    provider = make("anthropic", f"{llm.url}/v1", api_key="k")
    with pytest.raises(ProviderError, match="529"):
        await provider.complete_json(SYSTEM, USER, SCHEMA)


async def test_concurrency_is_bounded_per_provider(llm):
    for _ in range(4):
        llm.queue("POST", "/v1/chat/completions", chat_response('{"score": 1, "label": "c"}'), delay_s=0.1)
    provider = make("local", f"{llm.url}/v1", concurrency=2)
    await asyncio.gather(*(provider.complete_json(SYSTEM, USER, SCHEMA) for _ in range(4)))
    assert llm.max_in_flight == 2


def test_extract_json_handles_braces_in_strings_and_rejects_garbage():
    assert extract_json('noise {"a": "}{", "b": {"c": 1}} trailing') == {"a": "}{", "b": {"c": 1}}
    assert extract_json('[1, 2] then {"x": "y"}') == {"x": "y"}
    with pytest.raises(ValueError):
        extract_json("nothing {here")
    assert schema_errors({"score": True, "label": "x"}, SCHEMA) == ["$.score: expected integer, got bool"]


def test_build_provider_types_and_defaults():
    from roleradar.ai.providers import provider_type_infos
    from roleradar.config import Settings

    infos = {i.type.value: i for i in provider_type_infos(Settings(cli_providers=""))}
    assert set(infos) == {"local", "openrouter", "anthropic", "openai", "venice", "claude_cli", "codex_cli"}
    assert infos["openrouter"].default_base_url == "https://openrouter.ai/api/v1"
    assert infos["anthropic"].default_base_url == "https://api.anthropic.com/v1"
    assert infos["openai"].default_base_url == "https://api.openai.com/v1"
    assert infos["venice"].default_base_url == "https://api.venice.ai/api/v1"
    assert {t: i.default_model for t, i in infos.items()} == {
        "local": None,
        "openrouter": "anthropic/claude-sonnet-5.5",
        "anthropic": "claude-sonnet-5-5",
        "openai": "gpt-6.2-sol",
        "venice": "claude-sonnet-5-5",
        "claude_cli": None,
        "codex_cli": None,
    }
    assert infos["local"].requires_api_key is False and infos["local"].supports_web_search is False
    assert all(infos[t].available for t in ("local", "openrouter", "anthropic", "openai", "venice"))
    with pytest.raises(ValueError):
        build_provider(ProviderConfig(type="bogus", model="m"))


# ---------------------------------------------------------------- web search routing


async def test_anthropic_and_openai_accept_web_search_without_adding_a_search_tool(llm):
    llm.queue(
        "POST",
        "/v1/messages",
        anthropic_response(
            [{"type": "tool_use", "id": "t1", "name": "emit_json", "input": {"score": 9, "label": "a"}}]
        ),
    )
    llm.queue("POST", "/v1/responses", responses_response([responses_message('{"score": 5, "label": "r"}')]))
    anthropic = make("anthropic", f"{llm.url}/v1", api_key="k", web_search=True)
    await anthropic.complete_json(SYSTEM, USER, SCHEMA, web_search=True)
    assert [t["name"] for t in llm.last().json["tools"]] == ["emit_json"]

    openai = make("openai", f"{llm.url}/v1", api_key="k", web_search=True)
    await openai.complete_json(SYSTEM, USER, SCHEMA, web_search=True)
    assert "tools" not in llm.last().json


# ---------------------------------------------------------------- fatal errors and 429 backoff


@pytest.mark.parametrize(
    ("status", "phrase"),
    [(401, "API key rejected"), (402, "insufficient balance"), (403, "forbidden")],
)
async def test_auth_and_billing_statuses_raise_short_fatal_errors(llm, status, phrase):
    body = {"error": "Insufficient USD or Diem balance to complete request. " + "x" * 600}
    llm.queue("POST", "/api/v1/chat/completions", body, status=status)
    provider = make("venice", f"{llm.url}/api/v1", api_key="k")

    with pytest.raises(ProviderFatalError) as caught:
        await provider.complete_json(SYSTEM, USER, SCHEMA)

    assert caught.value.status == status
    assert phrase in str(caught.value) and f"HTTP {status}" in str(caught.value)
    assert str(caught.value).startswith("Venice: ") and len(str(caught.value)) < 120
    assert "Diem" in caught.value.body
    assert len(llm.requests) == 1


async def test_server_errors_are_not_fatal(llm):
    llm.queue("POST", "/api/v1/chat/completions", {"error": "boom"}, status=500)
    provider = make("venice", f"{llm.url}/api/v1", api_key="k")
    with pytest.raises(ProviderHTTPError) as caught:
        await provider.complete_json(SYSTEM, USER, SCHEMA)
    assert not isinstance(caught.value, ProviderFatalError)


def test_retry_after_comes_from_header_then_body_then_default():
    def failure(headers, text):
        with pytest.raises(ProviderHTTPError) as caught:
            check_response(httpx.Response(429, headers=headers, text=text))
        return caught.value.retry_after

    assert failure({"Retry-After": "7"}, "slow down") == 7
    assert (
        failure({}, '{"error":"Too many failed attempts (> 50). Please wait 30 seconds and try again"}') == 30
    )
    assert failure({}, "Please wait 12 seconds") == 12
    assert failure({"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}, "nope") == DEFAULT_RETRY_AFTER_S
    assert failure({}, "nope") == DEFAULT_RETRY_AFTER_S


@pytest.mark.parametrize(
    ("type_", "path", "ok"),
    [
        ("local", "/v1/chat/completions", chat_response('{"score": 1, "label": "a"}')),
        (
            "anthropic",
            "/v1/messages",
            anthropic_response(
                [{"type": "tool_use", "id": "t", "name": "emit_json", "input": {"score": 1, "label": "a"}}]
            ),
        ),
        ("openai", "/v1/responses", responses_response([responses_message('{"score": 1, "label": "a"}')])),
    ],
)
async def test_429_is_retried_after_the_advertised_wait(llm, type_, path, ok):
    llm.queue("POST", path, {"error": "rate limited"}, status=429, headers={"Retry-After": "0"})
    llm.queue("POST", path, ok)
    provider = make(type_, f"{llm.url}/v1", api_key="k")

    assert await provider.complete_json(SYSTEM, USER, SCHEMA) == {"score": 1, "label": "a"}
    assert len(llm.requests) == 2


async def test_429_gives_up_after_three_retries(llm):
    for _ in range(5):
        llm.queue("POST", "/v1/chat/completions", {"error": "slow"}, status=429, headers={"Retry-After": "0"})
    provider = make("local", f"{llm.url}/v1")

    with pytest.raises(ProviderHTTPError) as caught:
        await provider.complete_json(SYSTEM, USER, SCHEMA)

    assert caught.value.status == 429 and len(llm.requests) == 4


async def test_429_wait_is_capped(llm, monkeypatch):
    waits: list[float] = []
    real_sleep = asyncio.sleep

    async def fake_sleep(seconds):
        # Patching asyncio.sleep is process-wide; the mock server's uvicorn thread must keep real sleeps.
        if threading.current_thread() is not threading.main_thread():
            return await real_sleep(seconds)
        waits.append(seconds)

    monkeypatch.setattr(common.asyncio, "sleep", fake_sleep)
    llm.queue("POST", "/v1/chat/completions", "wait", status=429, headers={"Retry-After": "86400"})
    llm.queue("POST", "/v1/chat/completions", chat_response('{"score": 1, "label": "a"}'))

    await make("local", f"{llm.url}/v1").complete_json(SYSTEM, USER, SCHEMA)

    assert waits == [MAX_RETRY_WAIT_S]


# ---------------------------------------------------------------- usage accounting


def with_usage(response: dict, **usage: int) -> dict:
    return {**response, "usage": usage}


async def test_chat_usage_accumulates_and_counts_searched_requests(llm):
    reply = chat_response('{"score": 1, "label": "a"}')
    for _ in range(3):
        llm.queue(
            "POST", "/api/v1/chat/completions", with_usage(reply, prompt_tokens=100, completion_tokens=10)
        )
    provider = make("venice", f"{llm.url}/api/v1", api_key="k", web_search=True)
    assert provider.usage == {"calls": 0, "input_tokens": 0, "output_tokens": 0, "web_search_calls": 0}

    await provider.complete_json(SYSTEM, USER, SCHEMA)
    await provider.complete_json(SYSTEM, USER, SCHEMA)
    await provider.complete_json(SYSTEM, USER, SCHEMA, web_search=True)

    assert provider.usage == {"calls": 3, "input_tokens": 300, "output_tokens": 30, "web_search_calls": 1}


async def test_usage_tolerates_missing_or_malformed_usage(llm):
    llm.queue("POST", "/v1/chat/completions", chat_response('{"score": 1, "label": "a"}'))
    llm.queue(
        "POST",
        "/v1/chat/completions",
        with_usage(chat_response('{"score": 1, "label": "a"}'), prompt_tokens="many", completion_tokens=None),
    )
    provider = make("local", f"{llm.url}/v1")

    await provider.complete_json(SYSTEM, USER, SCHEMA)
    await provider.complete_json(SYSTEM, USER, SCHEMA)

    assert provider.usage == {"calls": 2, "input_tokens": 0, "output_tokens": 0, "web_search_calls": 0}


async def test_anthropic_usage_counts_agent_search_requests(llm):
    text = anthropic_response([{"type": "text", "text": "done"}])
    llm.queue("POST", "/v1/messages", with_usage(text, input_tokens=50, output_tokens=5))
    provider = make("anthropic", f"{llm.url}/v1", api_key="k", web_search=True)

    await provider.run_agent(AGENT_SYSTEM, AGENT_USER, [])

    assert provider.usage == {"calls": 1, "input_tokens": 50, "output_tokens": 5, "web_search_calls": 1}


async def test_openai_responses_usage(llm):
    reply = with_usage(
        responses_response([responses_message('{"score": 5, "label": "r"}')]),
        input_tokens=40,
        output_tokens=4,
    )
    llm.queue("POST", "/v1/responses", reply)
    provider = make("openai", f"{llm.url}/v1", api_key="k", web_search=True)

    await provider.complete_json(SYSTEM, USER, SCHEMA, web_search=True)

    assert provider.usage == {"calls": 1, "input_tokens": 40, "output_tokens": 4, "web_search_calls": 0}
