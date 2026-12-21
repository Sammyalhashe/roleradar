"""Per-provider CLI sign-in, the bwrap sandbox and who may use the CLI types, against fake CLIs and bwrap."""

import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

import pytest
from test_multiuser import KID, OWNER, _app_client

from roleradar import db
from roleradar.ai.providers import ProviderConfig, ProviderError, build_provider, cli_login
from roleradar.ai.providers import cli as cli_module
from roleradar.api.deps import provider_config
from roleradar.config import Settings, get_settings
from roleradar.models import Provider

CODEX_URL = "https://auth.openai.com/codex/device"
CLAUDE_URL = "https://claude.com/cai/oauth/authorize?code=true&client_id=abc&state=xyz"

SHIM = """\
#!{python}
import json, os, sys, time
here = os.path.dirname(os.path.abspath(__file__))
name, args = os.path.basename(sys.argv[0]), sys.argv[1:]
with open(os.path.join(here, "calls.jsonl"), "a") as log:
    entry = {{"bin": name, "argv": args, "env": dict(os.environ), "cwd": os.getcwd(), "pid": os.getpid()}}
    log.write(json.dumps(entry) + "\\n")
config = os.environ.get("CODEX_HOME") or os.environ.get("CLAUDE_CONFIG_DIR") or ""
creds = os.path.join(config, "auth.json" if name == "codex" else ".credentials.json")
signed_in = os.path.exists(creds)

if name == "codex" and args == ["login", "--device-auth"]:
    os.makedirs(config, exist_ok=True)
    sys.stdout.write(
        "Welcome to Codex [v0.169.0]\\nOpenAI's command-line coding agent\\n\\n"
        "Follow these steps to sign in with ChatGPT using device code authorization:\\n\\n"
        "1. Open this link in your browser and sign in to your account\\n"
        "   \\x1b[94m{codex_url}\\x1b[0m\\n\\n"
        "2. Enter this one-time code \\x1b[90m(expires in 15 minutes)\\x1b[0m\\n"
        "   \\x1b[94mF5YG-OQMQM\\x1b[0m\\n\\n"
        "Continue only if you started this login in Codex.\\n"
    )
    sys.stdout.flush()
    while not os.path.exists(os.path.join(here, "approve")):
        time.sleep(0.05)
    open(creds, "w").write("{{}}")
    sys.exit(0)
if name == "claude" and args == ["auth", "login"]:
    sys.stdout.write("Opening browser to sign in\\u2026\\n")
    sys.stdout.write("If the browser didn't open, visit: {claude_url}\\n")
    sys.stdout.write("Paste code here if prompted > ")
    sys.stdout.flush()
    code = sys.stdin.readline().strip()
    if code != "good-code":
        sys.stderr.write("Invalid code\\n")
        sys.exit(1)
    os.makedirs(config, exist_ok=True)
    open(creds, "w").write(code)
    sys.exit(0)
if args in (["login", "status"], ["auth", "status"]):
    print("Logged in" if signed_in else "Not logged in")
    sys.exit(0 if signed_in else 1)
with open(os.path.join(here, "stdin.txt"), "w") as sink:
    sink.write(sys.stdin.read())
if name == "codex":
    item = {{"type": "agent_message", "text": json.dumps({{"score": 1}})}}
    print(json.dumps({{"type": "item.completed", "item": item}}))
else:
    print(json.dumps({{"type": "result", "is_error": False, "result": json.dumps({{"score": 1}})}}))
"""

FAKE_BWRAP = """\
#!{python}
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
argv = sys.argv[1:]
with open(os.path.join(here, "bwrap.jsonl"), "a") as log:
    log.write(json.dumps(argv) + "\\n")
arity = {{"--proc": 1, "--dev": 1, "--tmpfs": 1, "--chdir": 1}}
arity.update({{"--ro-bind": 2, "--ro-bind-try": 2, "--bind": 2, "--setenv": 2}})
env, i = dict(os.environ), 0
while argv[i] != "--":
    flag = argv[i]
    if flag == "--clearenv":
        env = {{}}
    elif flag == "--setenv":
        env[argv[i + 1]] = argv[i + 2]
    i += 1 + arity.get(flag, 0)
os.execve(argv[i + 1], argv[i + 1:], env)
"""


class Fakes:
    def __init__(self, bin_dir: Path):
        self.dir = bin_dir

    def calls(self, name: str | None = None) -> list[dict]:
        log = self.dir / "calls.jsonl"
        calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return [c for c in calls if name is None or c["bin"] == name]

    def bwrap_calls(self) -> list[list[str]]:
        log = self.dir / "bwrap.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def stdin(self) -> str:
        return (self.dir / "stdin.txt").read_text()

    def approve(self) -> None:
        (self.dir / "approve").write_text("")


@pytest.fixture
def fakes(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = {"claude": SHIM, "codex": SHIM, "bwrap": FAKE_BWRAP}
    for name, template in fake.items():
        path = bin_dir / name
        path.write_text(template.format(python=sys.executable, codex_url=CODEX_URL, claude_url=CLAUDE_URL))
        path.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("ROLERADAR_CLI_PROVIDERS", "claude,codex")
    return Fakes(bin_dir)


@pytest.fixture
async def app(tmp_path_factory, fakes, monkeypatch):
    data = tmp_path_factory.mktemp("data")
    env = {
        "ROLERADAR_ACCESS_TEAM_DOMAIN": "https://team.example",
        "ROLERADAR_ACCESS_AUD": "roleradar-aud",
        "ROLERADAR_ADMIN_EMAILS": "owner@example.com",
    }
    async with await _app_client(data, monkeypatch, env) as client:
        client.data_dir = data
        yield client
    await cli_login.cancel_all()
    await db.dispose_engine()
    get_settings.cache_clear()


def use_sandbox(monkeypatch, mode: str) -> None:
    monkeypatch.setenv("ROLERADAR_CLI_SANDBOX", mode)
    get_settings.cache_clear()


async def add_provider(client, headers, type_: str = "codex_cli") -> dict:
    body = {"type": type_, "name": "Sub", "model": "default"}
    resp = await client.post("/api/providers", headers=headers, json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def login_state(client, headers, provider_id: int, until: str | None = None) -> dict:
    for _ in range(100):
        state = (await client.get(f"/api/providers/{provider_id}/login", headers=headers)).json()
        if until is None or state["status"] == until:
            return state
        await asyncio.sleep(0.05)
    raise AssertionError(f"login never reached {until}: {state}")


def is_dir(path: str | Path) -> bool:
    return Path(path).is_dir()


def exists(path: str | Path) -> bool:
    return Path(path).exists()


def private(path: str | Path) -> bool:
    return Path(path).stat().st_mode & 0o777 == 0o700


def process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def wait_dead(pid: int) -> None:
    for _ in range(100):
        if not process_alive(pid):
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"process {pid} is still alive")


# --- sign-in flows --------------------------------------------------------------------------------------


async def test_codex_login_returns_the_link_and_code_then_completes_on_approval(app, fakes):
    provider = await add_provider(app, OWNER)

    started = await app.post(f"/api/providers/{provider['id']}/login", headers=OWNER)

    assert started.status_code == 200, started.text
    expected = {"status": "pending", "url": CODEX_URL, "user_code": "F5YG-OQMQM", "needs_code": False}
    assert started.json().items() >= expected.items()
    assert (await login_state(app, OWNER, provider["id"]))["status"] == "pending"
    fakes.approve()
    done = await login_state(app, OWNER, provider["id"], until="done")
    assert done["signed_in"] is True and done["error"] is None


async def test_claude_login_returns_the_link_and_takes_the_code_on_stdin(app, fakes):
    provider = await add_provider(app, OWNER, "claude_cli")
    started = (await app.post(f"/api/providers/{provider['id']}/login", headers=OWNER)).json()
    assert started["url"] == CLAUDE_URL and started["needs_code"] is True and started["user_code"] is None

    resp = await app.post(
        f"/api/providers/{provider['id']}/login/code", headers=OWNER, json={"code": "good-code"}
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "done" and resp.json()["signed_in"] is True
    account = Path(fakes.calls("claude")[0]["env"]["CLAUDE_CONFIG_DIR"])
    assert (account / ".credentials.json").read_text() == "good-code"


async def test_a_rejected_claude_code_reports_the_failure(app):
    provider = await add_provider(app, OWNER, "claude_cli")
    await app.post(f"/api/providers/{provider['id']}/login", headers=OWNER)

    resp = await app.post(f"/api/providers/{provider['id']}/login/code", headers=OWNER, json={"code": "nope"})

    assert resp.json()["status"] == "failed" and "Invalid code" in resp.json()["error"]
    assert (await login_state(app, OWNER, provider["id"]))["signed_in"] is False


async def test_codex_has_no_code_to_paste(app):
    provider = await add_provider(app, OWNER)
    await app.post(f"/api/providers/{provider['id']}/login", headers=OWNER)
    resp = await app.post(f"/api/providers/{provider['id']}/login/code", headers=OWNER, json={"code": "x"})
    assert resp.status_code == 400


async def test_code_without_a_pending_login_is_a_conflict(app):
    provider = await add_provider(app, OWNER, "claude_cli")
    resp = await app.post(f"/api/providers/{provider['id']}/login/code", headers=OWNER, json={"code": "x"})
    assert resp.status_code == 409


async def test_cancel_kills_the_login_process(app, fakes):
    provider = await add_provider(app, OWNER)
    await app.post(f"/api/providers/{provider['id']}/login", headers=OWNER)
    [call] = fakes.calls("codex")
    resp = await app.delete(f"/api/providers/{provider['id']}/login", headers=OWNER)

    assert resp.status_code == 204
    await wait_dead(call["pid"])
    assert (await login_state(app, OWNER, provider["id"]))["status"] == "idle"


async def test_a_login_is_killed_after_the_timeout(app, fakes, monkeypatch):
    monkeypatch.setattr(cli_login, "LOGIN_TIMEOUT_S", 2)
    provider = await add_provider(app, OWNER)
    await app.post(f"/api/providers/{provider['id']}/login", headers=OWNER)

    state = await login_state(app, OWNER, provider["id"], until="failed")

    assert "timed out" in state["error"]
    await wait_dead(fakes.calls("codex")[0]["pid"])


async def test_login_that_exits_without_a_link_is_a_bad_gateway(app, fakes):
    (fakes.dir / "codex").write_text("#!/bin/sh\necho broken >&2\nexit 2\n")
    provider = await add_provider(app, OWNER)
    resp = await app.post(f"/api/providers/{provider['id']}/login", headers=OWNER)
    assert resp.status_code == 502 and "broken" in resp.json()["detail"]


# --- per-provider folders --------------------------------------------------------------------------------


async def test_each_provider_gets_its_own_folder_and_loses_it_on_delete(app, fakes):
    first, second = await add_provider(app, OWNER), await add_provider(app, OWNER)
    for provider in (first, second):
        resp = await app.post(f"/api/providers/{provider['id']}/test", headers=OWNER)
        assert resp.status_code == 200
    homes = [c["env"]["CODEX_HOME"] for c in fakes.calls("codex")]
    assert homes == [
        str(app.data_dir.resolve() / "cli-accounts" / str(first["id"])),
        str(app.data_dir.resolve() / "cli-accounts" / str(second["id"])),
    ]
    assert all(is_dir(h) and private(h) for h in homes)

    assert (await app.delete(f"/api/providers/{first['id']}", headers=OWNER)).status_code == 204

    assert not exists(homes[0]) and is_dir(homes[1])


async def test_sign_out_wipes_the_signed_in_folder(app, fakes):
    provider = await add_provider(app, OWNER)
    await app.post(f"/api/providers/{provider['id']}/login", headers=OWNER)
    fakes.approve()
    assert (await login_state(app, OWNER, provider["id"], until="done"))["signed_in"] is True

    await app.delete(f"/api/providers/{provider['id']}/login", headers=OWNER)

    state = await login_state(app, OWNER, provider["id"])
    assert state["status"] == "idle" and state["signed_in"] is False
    assert not (app.data_dir / "cli-accounts" / str(provider["id"])).exists()


async def test_deleting_a_provider_cancels_its_pending_login(app, fakes):
    provider = await add_provider(app, OWNER)
    await app.post(f"/api/providers/{provider['id']}/login", headers=OWNER)
    await app.delete(f"/api/providers/{provider['id']}", headers=OWNER)
    await wait_dead(fakes.calls("codex")[0]["pid"])


async def test_another_user_gets_404_on_the_login_routes(app, fakes, monkeypatch):
    use_sandbox(monkeypatch, "bwrap")
    mine = await add_provider(app, KID)
    for method, path, body in [
        ("POST", "login", None),
        ("GET", "login", None),
        ("DELETE", "login", None),
        ("POST", "login/code", {"code": "x"}),
    ]:
        resp = await app.request(method, f"/api/providers/{mine['id']}/{path}", headers=OWNER, json=body)
        assert resp.status_code == 404, (method, path)


async def test_login_routes_refuse_non_cli_providers(app):
    resp = await app.post(
        "/api/providers",
        headers=OWNER,
        json={"type": "openrouter", "name": "OR", "model": "m", "base_url": "https://openrouter.ai/api/v1"},
    )
    assert (await app.post(f"/api/providers/{resp.json()['id']}/login", headers=OWNER)).status_code == 400


# --- test connection -------------------------------------------------------------------------------------


async def test_connection_test_checks_the_sign_in_not_the_version(app, fakes):
    provider = await add_provider(app, OWNER)

    signed_out = (await app.post(f"/api/providers/{provider['id']}/test", headers=OWNER)).json()
    assert signed_out["ok"] is False and signed_out["message"].startswith("Not signed in")

    await app.post(f"/api/providers/{provider['id']}/login", headers=OWNER)
    fakes.approve()
    await login_state(app, OWNER, provider["id"], until="done")
    signed_in = (await app.post(f"/api/providers/{provider['id']}/test", headers=OWNER)).json()
    assert signed_in["ok"] is True and "Logged in" in signed_in["message"]
    assert all(c["argv"] != ["--version"] for c in fakes.calls())


async def test_unsaved_cli_provider_cannot_pass_the_test(app):
    body = {"type": "codex_cli", "name": "Sub", "model": "default"}
    result = (await app.post("/api/providers/test", headers=OWNER, json=body)).json()
    assert result["ok"] is False and "sign in" in result["message"].lower()


async def test_non_admins_still_see_not_signed_in(app, monkeypatch):
    use_sandbox(monkeypatch, "bwrap")
    provider = await add_provider(app, KID)
    result = (await app.post(f"/api/providers/{provider['id']}/test", headers=KID)).json()
    assert result["ok"] is False and result["message"].startswith("Not signed in")


# --- who may use the CLI types ---------------------------------------------------------------------------


async def test_non_admins_cannot_use_cli_types_without_the_sandbox(app):
    body = {"type": "codex_cli", "name": "Sub", "model": "default"}
    assert (await app.post("/api/providers", headers=KID, json=body)).status_code == 403
    assert (await app.post("/api/providers/test", headers=KID, json=body)).status_code == 403
    types = {t["type"]: t for t in (await app.get("/api/providers/types", headers=KID)).json()}
    assert types["codex_cli"]["admin_only"] is True and types["local"]["admin_only"] is True


async def test_non_admins_may_use_cli_types_with_the_sandbox_but_never_local(app, monkeypatch):
    use_sandbox(monkeypatch, "bwrap")
    for type_ in ("codex_cli", "claude_cli"):
        body = {"type": type_, "name": "Sub", "model": "default"}
        assert (await app.post("/api/providers", headers=KID, json=body)).status_code == 201
    local = {"type": "local", "name": "L", "model": "m", "base_url": "http://localhost:11434/v1"}
    assert (await app.post("/api/providers", headers=KID, json=local)).status_code == 403
    types = {t["type"]: t for t in (await app.get("/api/providers/types", headers=KID)).json()}
    assert types["codex_cli"]["admin_only"] is False and types["local"]["admin_only"] is True


async def test_non_admin_login_is_refused_once_the_sandbox_goes_away(app, monkeypatch):
    use_sandbox(monkeypatch, "bwrap")
    provider = await add_provider(app, KID)
    use_sandbox(monkeypatch, "none")
    assert (await app.post(f"/api/providers/{provider['id']}/login", headers=KID)).status_code == 403


# --- sandbox and environment -----------------------------------------------------------------------------


def test_bwrap_argv_isolates_and_binds_only_the_provider_folder(tmp_path):
    data = tmp_path / "data"
    account = data / "cli-accounts" / "7"
    argv = cli_module.bwrap_argv(
        bwrap="/bin/bwrap",
        binary="/nix/store/abc-codex/bin/codex",
        args=["exec", "hi"],
        account_dir=account,
        env={"HOME": str(account), "PATH": "/nix/store/abc-codex/bin"},
    )

    for flag in ("--unshare-all", "--share-net", "--die-with-parent", "--new-session", "--clearenv"):
        assert flag in argv
    writable = [argv[i + 1 : i + 3] for i, a in enumerate(argv) if a == "--bind"]
    assert writable == [[str(account), str(account)]]
    assert str(data) not in argv
    ro = {argv[i + 1] for i, a in enumerate(argv) if a in ("--ro-bind", "--ro-bind-try")}
    assert {"/nix/store", "/etc/ssl", "/etc/static", "/etc/resolv.conf", "/etc/hosts"} <= ro
    assert "/etc/nsswitch.conf" in ro
    assert argv.count("--ro-bind") == 1 and argv[argv.index("--ro-bind") + 1] == "/nix/store"
    assert ["--setenv", "HOME", str(account)] == argv[argv.index("--setenv") : argv.index("--setenv") + 3]
    assert argv[argv.index("--") :] == ["--", "/nix/store/abc-codex/bin/codex", "exec", "hi"]


def test_sandbox_path_is_the_binary_dir_plus_store_entries_only(tmp_path):
    host = os.pathsep.join(["/usr/bin", str(tmp_path), "/nix/store/zzz-git/bin"])
    path = cli_module.sandbox_path("/nix/store/abc-codex/bin/codex", host)
    assert path.split(os.pathsep) == ["/nix/store/abc-codex/bin", "/nix/store/zzz-git/bin"]


async def test_cli_runs_with_a_cleaned_environment_in_its_own_folder(app, fakes, monkeypatch):
    monkeypatch.setenv("ROLERADAR_SECRET_KEY", "super-secret")
    monkeypatch.setenv("ROLERADAR_MCP_TOKEN", "tok")
    account = app.data_dir / "cli-accounts" / "9"
    provider = build_provider(ProviderConfig(type="claude_cli", model="m", account_dir=str(account)))

    await provider.complete_json("s", "u", {"type": "object"})

    [call] = fakes.calls("claude")
    assert not [k for k in call["env"] if k.startswith("ROLERADAR_")]
    resolved = str(account.resolve())
    assert {call["env"][k] for k in ("HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME")} == {resolved}
    assert fakes.bwrap_calls() == []


async def test_sandboxed_cli_runs_through_bwrap_with_a_cleared_environment(app, fakes, monkeypatch):
    use_sandbox(monkeypatch, "bwrap")
    monkeypatch.setenv("ROLERADAR_SECRET_KEY", "super-secret")
    account = app.data_dir / "cli-accounts" / "9"
    provider = build_provider(ProviderConfig(type="codex_cli", model="m", account_dir=str(account)))

    await provider.complete_json("s", "u", {"type": "object"})

    [argv] = fakes.bwrap_calls()
    assert "--clearenv" in argv and "super-secret" not in " ".join(argv)
    [call] = fakes.calls("codex")
    assert not [k for k in call["env"] if k.startswith("ROLERADAR_")]
    assert call["env"]["HOME"] == call["env"]["CODEX_HOME"] == str(account.resolve())
    assert "SSL_CERT_FILE" in call["env"]


async def test_sandboxed_login_goes_through_bwrap_too(app, fakes, monkeypatch):
    use_sandbox(monkeypatch, "bwrap")
    provider = await add_provider(app, KID)
    await app.post(f"/api/providers/{provider['id']}/login", headers=KID)
    [argv] = fakes.bwrap_calls()
    assert argv[-2:] == ["login", "--device-auth"] and "--clearenv" in argv


async def test_missing_bwrap_is_a_clear_error(app, fakes, monkeypatch):
    use_sandbox(monkeypatch, "bwrap")
    (fakes.dir / "bwrap").unlink()
    provider = build_provider(
        ProviderConfig(type="codex_cli", model="m", account_dir=str(app.data_dir / "cli-accounts" / "1"))
    )
    result = await provider.test_connection()
    assert result.ok is False and "bwrap" in result.message


def test_settings_default_to_no_sandbox():
    assert Settings().cli_sandbox == "none"


# --- run-time enforcement and capability stripping ----------------------------------------------------


async def test_non_admin_owned_cli_provider_cannot_run_without_the_sandbox(app, fakes, monkeypatch):
    use_sandbox(monkeypatch, "bwrap")
    mine = await add_provider(app, KID)
    use_sandbox(monkeypatch, "none")
    async with db.sessionmaker()() as session:
        row = await session.get(Provider, mine["id"])
        config = provider_config(row)
    assert config.owner_is_admin is False

    with pytest.raises(ProviderError, match="sandbox"):
        await build_provider(config).complete_json("s", "u", {"type": "object"})
    assert fakes.calls() == []


async def test_admin_owned_cli_provider_still_runs_without_the_sandbox(app, fakes):
    mine = await add_provider(app, OWNER)
    async with db.sessionmaker()() as session:
        config = provider_config(await session.get(Provider, mine["id"]))
    assert config.owner_is_admin is True
    await build_provider(config).complete_json("s", "u", {"type": "object"})
    assert len(fakes.calls("codex")) == 1


def test_codex_args_disable_every_agent_capability_and_read_the_prompt_from_stdin():
    args = build_provider(ProviderConfig(type="codex_cli", model="default")).build_args(True)
    disabled = [args[i + 1] for i, a in enumerate(args) if a == "--disable"]
    assert disabled == list(cli_module.CODEX_DISABLED_FEATURES)
    assert {"shell_tool", "unified_exec", "apps", "plugins", "browser_use", "multi_agent"} <= set(disabled)
    assert args[args.index("--sandbox") + 1] == "read-only" and args[-1] == "-"


def test_claude_args_are_strict_about_mcp_and_search_only_for_non_admins():
    def args(**kw):
        config = ProviderConfig(type="claude_cli", model="default", web_search=True, **kw)
        return build_provider(config).build_args(True)

    admin = args()
    assert "--strict-mcp-config" in admin and "-p" in admin
    assert admin[admin.index("--tools") + 1] == "WebSearch,WebFetch"
    kid = args(owner_is_admin=False)
    assert kid[kid.index("--tools") + 1] == "WebSearch" == kid[kid.index("--allowedTools") + 1]


async def test_prompt_goes_on_stdin_and_claude_mcp_servers_are_off(app, fakes):
    account = app.data_dir / "cli-accounts" / "5"
    provider = build_provider(ProviderConfig(type="claude_cli", model="m", account_dir=str(account)))

    await provider.complete_json("SYSTEM-PROMPT", "USER-PROMPT", {"type": "object"})

    [call] = fakes.calls("claude")
    assert "USER-PROMPT" in fakes.stdin() and not any("USER-PROMPT" in a for a in call["argv"])
    assert call["env"]["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"


async def test_sandboxed_env_disables_claudeai_mcp_servers(app, fakes, monkeypatch):
    use_sandbox(monkeypatch, "bwrap")
    provider = build_provider(
        ProviderConfig(type="claude_cli", model="m", account_dir=str(app.data_dir / "cli-accounts" / "5"))
    )
    await provider.complete_json("s", "u", {"type": "object"})
    assert fakes.calls("claude")[0]["env"]["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"


# --- resource caps and lifecycle -------------------------------------------------------------------------


async def test_concurrent_cli_runs_are_capped(app, fakes, monkeypatch):
    monkeypatch.setenv("ROLERADAR_CLI_MAX_CONCURRENT", "1")
    get_settings.cache_clear()
    (fakes.dir / "slow").write_text("")
    original = fakes.dir / "codex"
    original.write_text(original.read_text().replace("signed_in = ", "time.sleep(0.4)\nsigned_in = ", 1))
    account = app.data_dir / "cli-accounts" / "5"
    provider = build_provider(ProviderConfig(type="codex_cli", model="m", account_dir=str(account)))

    started = time.monotonic()
    await asyncio.gather(*(provider.complete_json("s", "u", {"type": "object"}) for _ in range(2)))

    assert time.monotonic() - started >= 0.8


async def test_a_user_may_have_one_pending_login(app, fakes):
    first, second = await add_provider(app, OWNER), await add_provider(app, OWNER, "claude_cli")
    assert (await app.post(f"/api/providers/{first['id']}/login", headers=OWNER)).status_code == 200

    resp = await app.post(f"/api/providers/{second['id']}/login", headers=OWNER)

    assert resp.status_code == 409
    again = await app.post(f"/api/providers/{first['id']}/login", headers=OWNER)
    assert again.status_code == 200


async def test_creating_a_provider_starts_with_an_empty_folder(app):
    stale = app.data_dir / "cli-accounts" / "1"
    stale.mkdir(parents=True)
    (stale / "auth.json").write_text("someone else's login")

    provider = await add_provider(app, OWNER)

    assert provider["id"] == 1 and not exists(stale)


async def test_deleting_a_pending_login_keeps_existing_credentials(app, fakes):
    provider = await add_provider(app, OWNER)
    await app.post(f"/api/providers/{provider['id']}/login", headers=OWNER)
    fakes.approve()
    await login_state(app, OWNER, provider["id"], until="done")
    (fakes.dir / "approve").unlink()
    await app.post(f"/api/providers/{provider['id']}/login", headers=OWNER)

    await app.delete(f"/api/providers/{provider['id']}/login", headers=OWNER)

    state = await login_state(app, OWNER, provider["id"])
    assert state["status"] == "idle" and state["signed_in"] is True
    await app.delete(f"/api/providers/{provider['id']}/login", headers=OWNER)
    assert (await login_state(app, OWNER, provider["id"]))["signed_in"] is False


async def test_app_shutdown_cancels_pending_logins(app, fakes):
    from roleradar.main import lifespan

    provider = await add_provider(app, OWNER)
    await app.post(f"/api/providers/{provider['id']}/login", headers=OWNER)
    pid = fakes.calls("codex")[0]["pid"]
    app_instance = app._transport.app

    logger = logging.getLogger("roleradar")
    saved = (logger.handlers[:], logger.level, logger.propagate)
    try:
        async with lifespan(app_instance):
            pass
    finally:
        logger.handlers[:], logger.level, logger.propagate = saved

    await wait_dead(pid)
    assert cli_login.get(provider["id"]) is None
