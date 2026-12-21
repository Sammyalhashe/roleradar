import asyncio
import contextlib
import os
import re
import signal
import tempfile
import time
from dataclasses import dataclass, field
from typing import Literal

from roleradar.ai.providers.cli import STATUS_ARGS, STATUS_TIMEOUT_S, remove_account_dir, resolve_command
from roleradar.ai.providers.common import ProviderError

LOGIN_TIMEOUT_S = 15 * 60
LINK_WAIT_S = 30
CODE_EXIT_WAIT_S = 60
OUTPUT_TAIL_CHARS = 300

LOGIN_ARGS = {"claude": ["auth", "login"], "codex": ["login", "--device-auth"]}
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
LINK = re.compile(r"https://\S+")
CODEX_USER_CODE = re.compile(r"one-time code[^\n]*\n\s*([A-Z0-9]{3,}(?:-[A-Z0-9]{3,})+)")
CLAUDE_CODE_PROMPT = "Paste code here"


@dataclass
class Login:
    short_name: str
    proc: asyncio.subprocess.Process
    owner_id: int
    output: str = ""
    status: Literal["pending", "done", "failed"] = "pending"
    error: str | None = None
    watcher: asyncio.Task[None] | None = field(default=None, repr=False)
    finished: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    progress: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    @property
    def text(self) -> str:
        return ANSI.sub("", self.output)

    @property
    def url(self) -> str | None:
        match = LINK.search(self.text)
        return match.group(0) if match else None

    @property
    def user_code(self) -> str | None:
        match = CODEX_USER_CODE.search(self.text) if self.short_name == "codex" else None
        return match.group(1) if match else None

    @property
    def needs_code(self) -> bool:
        return self.short_name == "claude"

    @property
    def ready(self) -> bool:
        if self.url is None:
            return False
        return CLAUDE_CODE_PROMPT in self.text if self.needs_code else self.user_code is not None

    def tail(self) -> str:
        return " ".join(self.text.split())[-OUTPUT_TAIL_CHARS:]


# In-memory, so it is only correct while the app runs as a single uvicorn process.
_logins: dict[int, Login] = {}
_start_locks: dict[int, asyncio.Lock] = {}
_owners_starting: set[int] = set()


class LoginBusyError(ProviderError):
    pass


def _owner_busy(owner_id: int, provider_id: int) -> bool:
    pending = any(
        login.owner_id == owner_id and login.status == "pending"
        for other, login in _logins.items()
        if other != provider_id
    )
    return pending or owner_id in _owners_starting


def get(provider_id: int) -> Login | None:
    return _logins.get(provider_id)


def _kill(login: Login) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(login.proc.pid, signal.SIGKILL)


async def _watch(login: Login) -> None:
    async def pump() -> None:
        assert login.proc.stdout is not None
        while chunk := await login.proc.stdout.read(4096):
            login.output += chunk.decode(errors="replace")
            login.progress.set()
        await login.proc.wait()

    try:
        await asyncio.wait_for(pump(), LOGIN_TIMEOUT_S)
    except TimeoutError:
        _kill(login)
        await login.proc.wait()
        login.status, login.error = "failed", "Sign-in timed out; start again"
    else:
        if login.proc.returncode == 0:
            login.status = "done"
        else:
            login.status, login.error = "failed", login.tail() or f"exited with {login.proc.returncode}"
    finally:
        login.finished.set()
        login.progress.set()


async def cancel(provider_id: int) -> None:
    login = _logins.pop(provider_id, None)
    if login is None:
        return
    _kill(login)
    if login.watcher is not None:
        login.watcher.cancel()
        await asyncio.gather(login.watcher, return_exceptions=True)
    await login.proc.wait()


async def cancel_all() -> None:
    for provider_id in list(_logins):
        await cancel(provider_id)


async def start(provider_id: int, short_name: str, account_dir: str, owner_id: int) -> Login:
    """Replace any login for this provider and wait until the CLI has printed what the user must act on."""
    async with _start_locks.setdefault(provider_id, asyncio.Lock()):
        if _owner_busy(owner_id, provider_id):
            raise LoginBusyError("Another sign-in of yours is still pending; finish or cancel it first")
        _owners_starting.add(owner_id)
        try:
            return await _start(provider_id, short_name, account_dir, owner_id)
        finally:
            _owners_starting.discard(owner_id)


async def _start(provider_id: int, short_name: str, account_dir: str, owner_id: int) -> Login:
    await cancel(provider_id)
    argv, env = resolve_command(short_name, LOGIN_ARGS[short_name], account_dir)
    proc = await asyncio.create_subprocess_exec(
        *argv,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        cwd=tempfile.gettempdir(),
        start_new_session=True,
    )
    login = Login(short_name=short_name, proc=proc, owner_id=owner_id)
    _logins[provider_id] = login
    login.watcher = asyncio.create_task(_watch(login))
    deadline = time.monotonic() + LINK_WAIT_S
    while not login.ready and not login.finished.is_set() and (left := deadline - time.monotonic()) > 0:
        login.progress.clear()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(login.progress.wait(), left)
    if not login.ready:
        reason = login.tail() or "no output"
        if _logins.get(provider_id) is login:
            await cancel(provider_id)
        raise ProviderError(f"{short_name} did not produce a sign-in link: {reason}")
    return login


async def submit_code(login: Login, code: str) -> None:
    """Hand the pasted code to the waiting CLI and wait for it to finish."""
    assert login.proc.stdin is not None
    try:
        login.proc.stdin.write(f"{code}\n".encode())
        await login.proc.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(login.finished.wait(), CODE_EXIT_WAIT_S)


async def sign_out(provider_id: int, account_dir: str) -> None:
    await cancel(provider_id)
    await asyncio.to_thread(remove_account_dir, account_dir)


async def is_signed_in(short_name: str, account_dir: str) -> bool:
    if not await asyncio.to_thread(os.path.isdir, account_dir):
        return False
    try:
        argv, env = resolve_command(short_name, STATUS_ARGS[short_name], account_dir)
        proc = await asyncio.create_subprocess_exec(
            *argv,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=tempfile.gettempdir(),
            start_new_session=True,
        )
    except (ProviderError, OSError):
        return False
    try:
        return await asyncio.wait_for(proc.wait(), STATUS_TIMEOUT_S) == 0
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        await proc.wait()
        return False
