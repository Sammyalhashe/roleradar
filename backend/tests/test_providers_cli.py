"""CLI providers run against fake `claude`/`codex` shims on an isolated PATH; the real binaries never run."""

import json
import sys

import pytest

from roleradar.ai.providers import ProviderConfig, ProviderError, build_provider, provider_type_infos
from roleradar.ai.providers.base import Tool
from roleradar.ai.providers.cli import CODEX_DISABLED_FEATURES
from roleradar.config import Settings, get_settings

SCHEMA = {"type": "object", "properties": {"score": {"type": "integer"}}, "required": ["score"]}

SHIM = """\
#!{python}
import json, os, sys, time
args = sys.argv[1:]
with open(os.environ["SHIM_LOG"], "a") as log:
    log.write(json.dumps({{"bin": os.path.basename(sys.argv[0]), "argv": args}}) + "\\n")
prompt = "" if args in (["auth", "status"], ["login", "status"]) else sys.stdin.read()
with open(os.environ["SHIM_LOG"] + ".stdin", "a") as sink:
    sink.write(json.dumps(prompt) + "\\n")
if args in (["auth", "status"], ["login", "status"]):
    print("{status}")
    sys.exit(int(os.environ.get("SHIM_STATUS_EXIT", "0")))
time.sleep(float(os.environ.get("SHIM_SLEEP", "0")))
outputs = json.load(open(os.environ["SHIM_OUTPUTS"]))
index = sum(1 for _ in open(os.environ["SHIM_LOG"])) - 1
sys.stdout.write(outputs[min(index, len(outputs) - 1)])
sys.exit(int(os.environ.get("SHIM_EXIT", "0")))
"""


@pytest.fixture
def shims(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, status in [("claude", "Signed in as claude@example.com"), ("codex", "Logged in using ChatGPT")]:
        path = bin_dir / name
        path.write_text(SHIM.format(python=sys.executable, status=status))
        path.chmod(0o755)
    log, outputs = tmp_path / "argv.jsonl", tmp_path / "outputs.json"
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("SHIM_LOG", str(log))
    monkeypatch.setenv("SHIM_OUTPUTS", str(outputs))
    monkeypatch.setenv("ROLERADAR_CLI_PROVIDERS", "claude,codex")
    get_settings.cache_clear()

    class Shims:
        dir = bin_dir

        @staticmethod
        def outputs(*items: str) -> None:
            outputs.write_text(json.dumps(list(items)))

        @staticmethod
        def prompts() -> list[str]:
            sink = log.with_name(log.name + ".stdin")
            return [json.loads(line) for line in sink.read_text().splitlines() if json.loads(line)]

        @staticmethod
        def calls() -> list[dict]:
            return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    Shims.account = tmp_path / "account"
    yield Shims
    get_settings.cache_clear()


def claude_result(result: str, is_error: bool = False, usage: dict | None = None) -> str:
    data = {"type": "result", "subtype": "success", "is_error": is_error, "result": result}
    return json.dumps({**data, "usage": usage} if usage else data)


def codex_events(*texts: str, usage: dict | None = None) -> str:
    events = [{"type": "thread.started", "thread_id": "t1"}, {"type": "turn.started"}]
    events += [
        {"type": "item.completed", "item": {"id": f"i{n}", "type": "agent_message", "text": t}}
        for n, t in enumerate(texts)
    ]
    events.append({"type": "turn.completed", "usage": usage or {}})
    return "\n".join(json.dumps(e) for e in events) + "\n"


def cli(type_: str, shims, **kw):
    config = ProviderConfig(type=type_, model=kw.pop("model", "sonnet"), account_dir=str(shims.account), **kw)
    return build_provider(config)


async def test_claude_complete_json_argv_and_result_parsing(shims):
    shims.outputs(claude_result('```json\n{"score": 77}\n```'))
    provider = cli("claude_cli", shims)
    assert await provider.complete_json("SYS", "USER", SCHEMA) == {"score": 77}
    [call] = shims.calls()
    [prompt] = shims.prompts()
    assert call["bin"] == "claude"
    assert call["argv"] == [
        "-p",
        "--output-format",
        "json",
        "--no-session-persistence",
        "--strict-mcp-config",
        "--model",
        "sonnet",
        "--tools",
        "",
    ]
    assert prompt.startswith("SYS\n\n") and prompt.endswith("USER") and '"required": ["score"]' in prompt


async def test_claude_web_search_flags_and_agent_prompt(shims):
    shims.outputs(claude_result("final answer"))
    provider = cli("claude_cli", shims, web_search=True, model="default")

    async def never() -> str:
        raise AssertionError("CLI providers must not run backend tools")

    tool = Tool("probe_ats_board", "Check an ATS board", {"type": "object"}, never)
    result = await provider.run_agent("SYS", "USER", [tool])
    assert result.text == "final answer" and result.tool_calls == []
    argv = shims.calls()[0]["argv"]
    assert argv == [
        "-p",
        "--output-format",
        "json",
        "--no-session-persistence",
        "--strict-mcp-config",
        "--allowedTools",
        "WebSearch,WebFetch",
        "--tools",
        "WebSearch,WebFetch",
    ]
    [prompt] = shims.prompts()
    assert "NOT available" in prompt and "probe_ats_board: Check an ATS board" in prompt


async def test_claude_repair_round_trip_and_error(shims):
    shims.outputs(claude_result("I think the score is high"), claude_result('{"score": 3}'))
    provider = cli("claude_cli", shims)
    assert await provider.complete_json("SYS", "USER", SCHEMA) == {"score": 3}
    second_prompt = shims.prompts()[1]
    assert "ASSISTANT:\nI think the score is high" in second_prompt and "corrected JSON" in second_prompt

    shims.outputs(claude_result("rate limited", is_error=True))
    with pytest.raises(ProviderError, match="rate limited"):
        await provider.complete_json("SYS", "USER", SCHEMA)


async def test_codex_argv_and_jsonl_parsing(shims):
    shims.outputs(codex_events("thinking...", '{"score": 64}'))
    provider = cli("codex_cli", shims, model="gpt-5-codex", web_search=True)
    assert await provider.complete_json("SYS", "USER", SCHEMA, web_search=True) == {"score": 64}
    [call] = shims.calls()
    assert call["bin"] == "codex"
    disabled = [part for f in CODEX_DISABLED_FEATURES for part in ("--disable", f)]
    assert call["argv"][:-1] == [
        "exec",
        "--json",
        "--skip-git-repo-check",
        "--ephemeral",
        "--sandbox",
        "read-only",
        *disabled,
        "--model",
        "gpt-5-codex",
        "-c",
        'web_search="live"',
    ]
    assert call["argv"][-1] == "-" and shims.prompts()[0].startswith("SYS\n\n")


async def test_codex_without_agent_message_raises(shims):
    shims.outputs(json.dumps({"type": "turn.failed", "error": {"message": "quota exceeded"}}) + "\n")
    with pytest.raises(ProviderError, match="quota exceeded"):
        await cli("codex_cli", shims).run_agent("s", "u", [])


async def test_cli_nonzero_exit_and_timeout(shims, monkeypatch):
    shims.outputs("")
    monkeypatch.setenv("SHIM_EXIT", "3")
    with pytest.raises(ProviderError, match="exited with 3"):
        await cli("claude_cli", shims).run_agent("s", "u", [])
    monkeypatch.setenv("SHIM_EXIT", "0")
    monkeypatch.setenv("SHIM_SLEEP", "5")
    with pytest.raises(ProviderError, match="timed out"):
        await cli("codex_cli", shims, timeout_s=1).run_agent("s", "u", [])


async def test_cli_test_connection_reports_path_and_sign_in_status(shims, monkeypatch):
    claude = await cli("claude_cli", shims).test_connection()
    assert claude.ok and claude.message == f"{shims.dir / 'claude'}: Signed in as claude@example.com"
    codex = await cli("codex_cli", shims).test_connection()
    assert codex.ok and "Logged in using ChatGPT" in codex.message
    assert [c["argv"] for c in shims.calls()] == [["auth", "status"], ["login", "status"]]

    monkeypatch.setenv("SHIM_STATUS_EXIT", "1")
    signed_out = await cli("codex_cli", shims).test_connection()
    assert not signed_out.ok and signed_out.message.startswith("Not signed in")


async def test_cli_binary_from_server_settings(shims, tmp_path, monkeypatch):
    custom = tmp_path / "my-claude"
    custom.write_text((shims.dir / "claude").read_text())
    custom.chmod(0o755)
    monkeypatch.setenv("ROLERADAR_CLAUDE_BIN", str(custom))
    get_settings.cache_clear()
    result = await cli("claude_cli", shims).test_connection()
    assert result.ok and result.message.startswith(str(custom))


async def test_cli_disabled_server_side_refuses_to_run(shims, monkeypatch):
    monkeypatch.setenv("ROLERADAR_CLI_PROVIDERS", "codex")
    get_settings.cache_clear()
    result = await cli("claude_cli", shims).test_connection()
    assert not result.ok and "ROLERADAR_CLI_PROVIDERS" in result.message
    with pytest.raises(ProviderError, match="ROLERADAR_CLI_PROVIDERS"):
        await cli("claude_cli", shims).run_agent("s", "u", [])
    assert shims.calls() == []


def test_availability_gating(shims, tmp_path, monkeypatch):
    def infos(cli_providers: str) -> dict:
        return {i.type.value: i for i in provider_type_infos(Settings(cli_providers=cli_providers))}

    disabled = infos("")
    assert (
        not disabled["claude_cli"].available
        and "ROLERADAR_CLI_PROVIDERS" in disabled["claude_cli"].unavailable_reason
    )
    assert not disabled["codex_cli"].available

    enabled = infos("claude, codex")
    assert enabled["claude_cli"].available and enabled["claude_cli"].unavailable_reason is None
    assert enabled["codex_cli"].available

    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    missing = infos("claude,codex")
    assert not missing["claude_cli"].available and "not found" in missing["claude_cli"].unavailable_reason
    assert infos("claude")["local"].available


async def test_cli_search_tools_need_both_the_flag_and_the_request(shims):
    shims.outputs(claude_result('{"score": 1}'), codex_events('{"score": 1}'))
    claude = cli("claude_cli", shims, web_search=True)
    await claude.complete_json("SYS", "USER", SCHEMA)
    assert shims.calls()[0]["argv"][-2:] == ["--tools", ""]
    assert "WebSearch,WebFetch" not in shims.calls()[0]["argv"]

    codex = cli("codex_cli", shims, web_search=True)
    await codex.complete_json("SYS", "USER", SCHEMA)
    assert 'web_search="live"' not in shims.calls()[1]["argv"]


async def test_claude_usage_is_recorded_and_searched_calls_counted(shims):
    usage = {"input_tokens": 120, "output_tokens": 12, "cache_read_input_tokens": 5}
    shims.outputs(claude_result('{"score": 1}', usage=usage), claude_result("answer"))
    provider = cli("claude_cli", shims, web_search=True)

    await provider.complete_json("SYS", "USER", SCHEMA)
    await provider.run_agent("SYS", "USER", [])

    assert provider.usage == {"calls": 2, "input_tokens": 120, "output_tokens": 12, "web_search_calls": 1}


async def test_codex_usage_from_turn_completed(shims):
    shims.outputs(codex_events('{"score": 1}', usage={"input_tokens": 90, "output_tokens": 9}))
    provider = cli("codex_cli", shims)

    await provider.complete_json("SYS", "USER", SCHEMA)

    assert provider.usage == {"calls": 1, "input_tokens": 90, "output_tokens": 9, "web_search_calls": 0}
