import asyncio
import json
import logging
import os
import shutil
import signal
import tempfile
from pathlib import Path
from typing import Any

from roleradar.ai.providers.base import AgentResult, Tool
from roleradar.ai.providers.common import BaseProvider, Message, ProviderError
from roleradar.config import Settings, get_settings
from roleradar.schemas import ConnectionTestResult

log = logging.getLogger(__name__)

STATUS_TIMEOUT_S = 30
NOT_SIGNED_IN = "Not signed in"
STATUS_ARGS = {"claude": ["auth", "status"], "codex": ["login", "status"]}
NIX_STORE = "/nix/store"
CODEX_DISABLED_FEATURES = (
    "shell_tool",
    "unified_exec",
    "apps",
    "plugins",
    "remote_plugin",
    "browser_use",
    "browser_use_external",
    "computer_use",
    "image_generation",
    "code_mode_host",
    "view_image",
    "multi_agent",
)
SANDBOX_CA_BUNDLE = "/etc/ssl/certs/ca-certificates.crt"
SANDBOX_READ_ONLY_ETC = ("/etc/ssl", "/etc/static", "/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf")


class CLIExitError(ProviderError):
    pass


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


def account_dir_for(provider_id: int, settings: Settings | None = None) -> Path:
    return (settings or get_settings()).data_dir.resolve() / "cli-accounts" / str(provider_id)


def prepare_account_dir(account_dir: str | Path) -> Path:
    path = Path(account_dir)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path.resolve()


def sandbox_path(binary: str, host_path: str) -> str:
    """The binary's directory plus the host PATH entries that live in the Nix store."""
    dirs = [os.path.dirname(binary)]
    for entry in host_path.split(os.pathsep):
        resolved = os.path.realpath(entry) if entry else ""
        if resolved.startswith(f"{NIX_STORE}/") and resolved not in dirs:
            dirs.append(resolved)
    return os.pathsep.join(dirs)


def bwrap_argv(
    *, bwrap: str, binary: str, args: list[str], account_dir: Path, env: dict[str, str]
) -> list[str]:
    isolation = ["--unshare-all", "--share-net", "--die-with-parent", "--new-session", "--clearenv"]
    binds = ["--ro-bind", NIX_STORE, NIX_STORE]
    for path in SANDBOX_READ_ONLY_ETC:
        binds += ["--ro-bind-try", path, path]
    binds += [
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--bind",
        str(account_dir),
        str(account_dir),
    ]
    setenv = [part for key, value in env.items() for part in ("--setenv", key, value)]
    return [bwrap, *isolation, *binds, "--chdir", "/tmp", *setenv, "--", binary, *args]


def remove_account_dir(account_dir: str | Path) -> None:
    def warn(_func: Any, path: str, error: BaseException) -> None:
        if not isinstance(error, FileNotFoundError):
            log.warning("could not remove %s: %s", path, error)

    shutil.rmtree(account_dir, onexc=warn)


def resolve_command(
    short_name: str,
    args: list[str],
    account_dir: str | None,
    settings: Settings | None = None,
    owner_is_admin: bool = True,
) -> tuple[list[str], dict[str, str]]:
    """The argv and environment to run a CLI inside its provider's own sign-in folder."""
    settings = settings or get_settings()
    binary, reason = resolve_binary(short_name, settings)
    if binary is None:
        raise ProviderError(reason)
    if settings.cli_sandbox != "bwrap" and not owner_is_admin:
        raise ProviderError(
            "CLI providers of non-admin users need ROLERADAR_CLI_SANDBOX=bwrap (sandbox is off)"
        )
    if account_dir is None:
        raise ProviderError(f"{NOT_SIGNED_IN}. Save the provider, then use Sign in.")
    account = prepare_account_dir(account_dir)
    config_env = {
        "HOME": str(account),
        "CLAUDE_CONFIG_DIR": str(account),
        "CODEX_HOME": str(account),
        "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
    }
    host_path = os.environ.get("PATH", "")
    if settings.cli_sandbox != "bwrap":
        host_env = {k: v for k, v in os.environ.items() if not k.startswith("ROLERADAR_")}
        return [binary, *args], {**host_env, **config_env}
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        raise ProviderError("'bwrap' binary not found on PATH, but ROLERADAR_CLI_SANDBOX=bwrap")
    real = os.path.realpath(binary)
    sandbox_env = {**config_env, "PATH": sandbox_path(real, host_path), "SSL_CERT_FILE": SANDBOX_CA_BUNDLE}
    argv = bwrap_argv(bwrap=bwrap, binary=real, args=args, account_dir=account, env=sandbox_env)
    return argv, {"PATH": host_path}


_slots: tuple[asyncio.AbstractEventLoop, int, asyncio.Semaphore] | None = None


def _run_slots() -> asyncio.Semaphore:
    """One semaphore per loop and limit, so a settings change or a new loop starts clean."""
    global _slots
    loop, limit = asyncio.get_running_loop(), max(1, get_settings().cli_max_concurrent)
    if _slots is None or _slots[0] is not loop or _slots[1] != limit:
        _slots = (loop, limit, asyncio.Semaphore(limit))
    return _slots[2]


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

    async def _exec(self, args: list[str], timeout_s: float, stdin_text: str | None = None) -> str:
        if stdin_text is None:
            return await self._run(args, timeout_s, None)
        async with _run_slots():
            return await self._run(args, timeout_s, stdin_text.encode())

    async def _run(self, args: list[str], timeout_s: float, stdin_data: bytes | None) -> str:
        argv, env = resolve_command(
            self.short_name, args, self.config.account_dir, owner_is_admin=self.config.owner_is_admin
        )
        proc = await asyncio.create_subprocess_exec(
            *argv,
            env=env,
            stdin=asyncio.subprocess.DEVNULL if stdin_data is None else asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=tempfile.gettempdir(),
            start_new_session=True,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(stdin_data), timeout_s)
        except BaseException as e:
            await _kill_process_group(proc)
            if isinstance(e, TimeoutError):
                raise ProviderError(f"{self.short_name} CLI timed out after {timeout_s}s") from None
            raise
        if proc.returncode != 0:
            detail = (err or out).decode(errors="replace").strip()[-500:]
            raise CLIExitError(f"{self.short_name} CLI exited with {proc.returncode}: {detail}")
        return out.decode(errors="replace")

    async def test_connection(self) -> ConnectionTestResult:
        try:
            binary = self._binary()
            status = " ".join((await self._exec(STATUS_ARGS[self.short_name], STATUS_TIMEOUT_S)).split())
        except CLIExitError as e:
            log.warning("%s status check failed: %s", self.short_name, e)
            return ConnectionTestResult(ok=False, message=f"{NOT_SIGNED_IN}. Use Sign in on this provider.")
        except (ProviderError, OSError) as e:
            return ConnectionTestResult(ok=False, message=str(e))
        return ConnectionTestResult(ok=True, message=f"{binary}: {status[:200]}")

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

    def build_args(self, web_search: bool) -> list[str]:
        # WebFetch runs on the host network, so only admins get it.
        allowed = "WebSearch,WebFetch" if self.config.owner_is_admin else "WebSearch"
        tools = ["--allowedTools", allowed, "--tools", allowed]
        return [
            "-p",
            "--output-format",
            "json",
            "--no-session-persistence",
            "--strict-mcp-config",
            *self._model_args(),
            *(tools if web_search else ["--tools", ""]),
        ]

    async def _prompt(self, prompt: str, web_search: bool) -> str:
        out = await self._exec(self.build_args(web_search), self.config.timeout_s, prompt)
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

    def build_args(self, web_search: bool) -> list[str]:
        disabled = [part for feature in CODEX_DISABLED_FEATURES for part in ("--disable", feature)]
        web = ["-c", 'web_search="live"'] if web_search else []
        return [
            "exec",
            "--json",
            "--skip-git-repo-check",
            "--ephemeral",
            "--sandbox",
            "read-only",
            *disabled,
            *self._model_args(),
            *web,
            "-",
        ]

    async def _prompt(self, prompt: str, web_search: bool) -> str:
        out = await self._exec(self.build_args(web_search), self.config.timeout_s, prompt)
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
