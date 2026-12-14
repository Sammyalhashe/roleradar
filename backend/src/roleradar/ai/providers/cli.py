import asyncio
import json
import os
import shutil
import signal
import tempfile
from typing import Any

from roleradar.ai.providers.base import AgentResult, Tool
from roleradar.ai.providers.common import BaseProvider, Message, ProviderError
from roleradar.config import Settings, get_settings
from roleradar.schemas import ConnectionTestResult

VERSION_TIMEOUT_S = 30


def resolve_binary(short_name: str, settings: Settings | None = None) -> tuple[str | None, str | None]:
    """Return (path, None) when the CLI is enabled server-side and found, else (None, reason)."""
    settings = settings or get_settings()
    if short_name not in settings.enabled_cli_providers:
        return None, f"'{short_name}' is not listed in ROLERADAR_CLI_PROVIDERS on the server"
    configured = getattr(settings, f"{short_name}_bin") or short_name
    path = shutil.which(configured)
    if path is None:
        return None, f"'{configured}' binary not found on PATH"
    return path, None


async def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    await asyncio.shield(proc.wait())


class CLIProvider(BaseProvider):
    short_name = ""

    def _binary(self) -> str:
        path, reason = resolve_binary(self.short_name)
        if path is None:
            raise ProviderError(reason)
        return path

    def _model_args(self) -> list[str]:
        model = (self.config.model or "").strip()
        return ["--model", model] if model and model != "default" else []

    async def _exec(self, args: list[str], timeout_s: float) -> str:
        proc = await asyncio.create_subprocess_exec(
            self._binary(),
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=tempfile.gettempdir(),
            start_new_session=True,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout_s)
        except BaseException as e:
            await _kill_process_group(proc)
            if isinstance(e, TimeoutError):
                raise ProviderError(f"{self.short_name} CLI timed out after {timeout_s}s") from None
            raise
        if proc.returncode != 0:
            detail = (err or out).decode(errors="replace").strip()[-500:]
            raise ProviderError(f"{self.short_name} CLI exited with {proc.returncode}: {detail}")
        return out.decode(errors="replace")

    async def test_connection(self) -> ConnectionTestResult:
        try:
            binary = self._binary()
            version = " ".join((await self._exec(["--version"], VERSION_TIMEOUT_S)).split())
        except (ProviderError, OSError) as e:
            return ConnectionTestResult(ok=False, message=str(e))
        return ConnectionTestResult(ok=True, message=f"{binary}: {version[:200]}")

    async def _complete_text(
        self, system: str, messages: list[Message], json_schema: dict[str, Any], web_search: bool
    ) -> str:
        return await self._prompt(_flatten(system, messages), web_search)

    async def _agent_loop(self, system: str, user: str, tools: list[Tool], max_steps: int) -> AgentResult:
        unavailable = "\n".join(f"- {t.name}: {t.description}" for t in tools)
        note = (
            "\n\nThe following backend tools are NOT available in this environment; "
            f"use your own web search if you have it, otherwise answer from knowledge:\n{unavailable}"
            if tools
            else ""
        )
        return AgentResult(
            text=await self._prompt(
                _flatten(system + note, [{"role": "user", "content": user}]), self.config.web_search
            )
        )

    async def _prompt(self, prompt: str, web_search: bool) -> str:
        raise NotImplementedError


class ClaudeCLIProvider(CLIProvider):
    short_name = "claude"

    def build_args(self, prompt: str, web_search: bool) -> list[str]:
        tools = ["--allowedTools", "WebSearch,WebFetch", "--tools", "WebSearch,WebFetch"]
        return [
            "-p",
            prompt,
            "--output-format",
            "json",
            "--no-session-persistence",
            *self._model_args(),
            *(tools if web_search else ["--tools", ""]),
        ]

    async def _prompt(self, prompt: str, web_search: bool) -> str:
        out = await self._exec(self.build_args(prompt, web_search), self.config.timeout_s)
        try:
            data = json.loads(out)
        except json.JSONDecodeError as e:
            raise ProviderError(f"claude CLI returned non-JSON output: {out[:200]}") from e
        if isinstance(data, list):
            data = next((d for d in reversed(data) if isinstance(d, dict) and d.get("type") == "result"), {})
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        self.record_usage(usage.get("input_tokens"), usage.get("output_tokens"), web_search)
        if data.get("is_error") or "result" not in data:
            raise ProviderError(f"claude CLI reported an error: {str(data.get('result', data))[:300]}")
        return str(data["result"])


class CodexCLIProvider(CLIProvider):
    short_name = "codex"

    def build_args(self, prompt: str, web_search: bool) -> list[str]:
        web = ["-c", 'web_search="live"'] if web_search else []
        return [
            "exec",
            "--json",
            "--skip-git-repo-check",
            "--ephemeral",
            "--sandbox",
            "read-only",
            *self._model_args(),
            *web,
            prompt,
        ]

    async def _prompt(self, prompt: str, web_search: bool) -> str:
        out = await self._exec(self.build_args(prompt, web_search), self.config.timeout_s)
        final, error, usage = None, None, {}
        for line in out.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            item, msg = event.get("item") or {}, event.get("msg") or {}
            if event.get("type") == "item.completed" and item.get("type") == "agent_message":
                final = item.get("text", "")
            elif msg.get("type") == "agent_message":
                final = msg.get("message", "")
            elif event.get("type") in ("error", "turn.failed"):
                error = event.get("message") or (event.get("error") or {}).get("message")
            elif event.get("type") == "turn.completed" and isinstance(event.get("usage"), dict):
                usage = event["usage"]
        self.record_usage(usage.get("input_tokens"), usage.get("output_tokens"), web_search)
        if final is None:
            raise ProviderError(f"codex CLI produced no agent message{f': {error}' if error else ''}")
        return final


def _flatten(system: str, messages: list[Message]) -> str:
    if len(messages) == 1:
        return f"{system}\n\n{messages[0]['content']}"
    turns = "\n\n".join(f"{m['role'].upper()}:\n{m['content']}" for m in messages)
    return f"{system}\n\n{turns}"
