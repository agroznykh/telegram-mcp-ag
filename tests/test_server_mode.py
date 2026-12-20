"""Server mode (HTTP): what must hold before the server starts, and what it answers.

Every check runs in a fresh interpreter with made-up credentials and sessions
(importing the server registers tools on a process-wide MCP instance). Nothing
touches the network: Telegram's connect is replaced by a stand-in that fails the
test, and upstream's ``runner.main`` is replaced by a marker.
"""

import json
import os
import subprocess
import sys

import pytest
from telethon.crypto import AuthKey
from telethon.sessions import StringSession

# A made-up key: long enough, printable ASCII. Must never show up in any output.
GOOD_KEY = "k" * 8 + "Zq9" * 10 + "test-only-not-a-secret"


def _session() -> str:
    session = StringSession()
    session.set_dc(2, "149.154.167.51", 443)
    session.auth_key = AuthKey(data=os.urandom(256))
    return session.save()


def _env(tmp_path, session: bool = True, **extra: str) -> dict:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("TELEGRAM_", "MCP_"))
    }
    env.update(
        HOME=str(tmp_path),
        USERPROFILE=str(tmp_path),
        TELEGRAM_API_ID="1",
        TELEGRAM_API_HASH="test-hash",
    )
    if session:
        env["TELEGRAM_SESSION_STRING"] = _session()
    env.update(extra)
    # The child writes Russian texts: UTF-8 on every OS, and the same one we decode with.
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _run(script: str, env: dict, *argv: str):
    return subprocess.run(
        [sys.executable, "-c", script, *argv],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


_START = """
import sys
import telethon

async def connect(self, *args, **kwargs):
    raise AssertionError("the server must not touch Telegram while starting")

telethon.TelegramClient.connect = connect

from telegram_mcp_ag import server

server._runner.main = lambda: print("runner-called", server._serve_mode.is_http())


async def _login_server():
    print("login-server-called")


server._run_login_server = _login_server
sys.argv = ["telegram-mcp-ag", *sys.argv[1:]]
server.main()
"""


def _start(tmp_path, *argv, session=True, **extra):
    return _run(_START, _env(tmp_path, session=session, **extra), *argv)


def _all_output(done) -> str:
    return done.stdout + done.stderr


def test_stdio_is_not_affected(tmp_path):
    done = _start(tmp_path)
    assert done.returncode == 0, done.stderr
    assert "runner-called False" in done.stdout


def test_http_without_key_does_not_start(tmp_path):
    done = _start(tmp_path, MCP_TRANSPORT="http")
    assert done.returncode == 1
    assert "runner-called" not in done.stdout
    assert "TELEGRAM_MCP_HTTP_TOKEN" in done.stderr
    assert "config.env" in done.stderr
    assert "Traceback" not in done.stderr


@pytest.mark.parametrize("blank", ["", "   ", "\t "])
def test_blank_key_is_no_key(tmp_path, blank):
    done = _start(tmp_path, MCP_TRANSPORT="http", TELEGRAM_MCP_HTTP_TOKEN=blank)
    assert done.returncode == 1
    assert "не задан ключ" in done.stderr
    assert "runner-called" not in done.stdout


def test_short_key_is_refused_in_russian_without_traceback(tmp_path):
    short = "abcdefghij"
    done = _start(tmp_path, MCP_TRANSPORT="http", TELEGRAM_MCP_HTTP_TOKEN=short)
    assert done.returncode == 1
    assert "слишком короткий" in done.stderr
    assert "32" in done.stderr
    assert "Traceback" not in done.stderr
    assert short not in _all_output(done)


def test_key_with_unprintable_characters_is_refused(tmp_path):
    bad = "x" * 40 + " tail"
    done = _start(tmp_path, MCP_TRANSPORT="http", TELEGRAM_MCP_HTTP_TOKEN=bad)
    assert done.returncode == 1
    assert "Traceback" not in done.stderr
    assert "пробел" in done.stderr
    assert "x" * 40 not in _all_output(done)


def test_http_without_session_points_to_terminal_login(tmp_path):
    done = _start(tmp_path, session=False, MCP_TRANSPORT="http", TELEGRAM_MCP_HTTP_TOKEN=GOOD_KEY)
    assert done.returncode == 1
    assert "telegram-mcp-ag-login" in done.stderr
    # The QR login mode must not come up, and nothing may be left of its throwaway folder.
    assert "login-server-called" not in done.stdout
    assert "runner-called" not in done.stdout
    assert GOOD_KEY not in _all_output(done)


def test_stdio_without_session_still_goes_to_login_mode(tmp_path):
    done = _start(tmp_path, session=False)
    assert done.returncode == 0, done.stderr
    assert "login-server-called" in done.stdout


def test_sse_is_refused(tmp_path):
    done = _start(tmp_path, MCP_TRANSPORT="sse", TELEGRAM_MCP_HTTP_TOKEN=GOOD_KEY)
    assert done.returncode == 1
    assert "stdio" in done.stderr and "http" in done.stderr.lower()
    assert "runner-called" not in done.stdout
    assert GOOD_KEY not in _all_output(done)


def test_transport_flag_is_checked_like_the_variable(tmp_path):
    done = _start(tmp_path, "--transport", "http")
    assert done.returncode == 1
    assert "TELEGRAM_MCP_HTTP_TOKEN" in done.stderr
    sse = _start(tmp_path, "--transport", "sse", TELEGRAM_MCP_HTTP_TOKEN=GOOD_KEY)
    assert sse.returncode == 1
    no_session = _start(
        tmp_path, "--transport", "http", session=False, TELEGRAM_MCP_HTTP_TOKEN=GOOD_KEY
    )
    assert no_session.returncode == 1
    assert "telegram-mcp-ag-login" in no_session.stderr


def test_flag_stdio_does_not_beat_the_variable(tmp_path):
    # Upstream copies the flag into MCP_TRANSPORT only when it is not stdio.
    done = _start(tmp_path, "--transport", "stdio", MCP_TRANSPORT="http")
    assert done.returncode == 1
    assert "TELEGRAM_MCP_HTTP_TOKEN" in done.stderr


_ENV_PROBE = _START.replace(
    'server._runner.main = lambda: print("runner-called", server._serve_mode.is_http())',
    "import os\n\n\n"
    "def _main():\n"
    '    print("runner-called", server._serve_mode.is_http())\n'
    "    print(sorted(n for n in os.environ if n.startswith('MCP_')))\n\n\n"
    "server._runner.main = _main",
)
assert "_main" in _ENV_PROBE


@pytest.mark.parametrize(
    "name", ["MCP_TRANSPORT", "MCP_HOST", "MCP_PORT", "MCP_ALLOWED_HOSTS", "MCP_ALLOWED_ORIGINS"]
)
@pytest.mark.parametrize("blank", ["", "  "])
def test_blank_settings_are_dropped_in_stdio(tmp_path, name, blank):
    done = _run(_ENV_PROBE, _env(tmp_path, **{name: blank}))
    assert done.returncode == 0, done.stderr
    assert "runner-called False" in done.stdout
    assert name not in done.stdout.split("runner-called False", 1)[1]


@pytest.mark.parametrize("name", ["MCP_HOST", "MCP_PORT", "MCP_ALLOWED_HOSTS", "MCP_ALLOWED_ORIGINS"])
def test_blank_settings_are_dropped_in_http(tmp_path, name):
    done = _run(
        _ENV_PROBE,
        _env(tmp_path, MCP_TRANSPORT="http", TELEGRAM_MCP_HTTP_TOKEN=GOOD_KEY, **{name: ""}),
    )
    assert done.returncode == 0, done.stderr
    tail = done.stdout.split("runner-called True", 1)[1]
    assert name not in tail
    assert "MCP_TRANSPORT" in tail


def test_blank_transport_from_config_does_not_hide_the_flag(tmp_path):
    done = _run(_ENV_PROBE, _env(tmp_path, MCP_TRANSPORT="", TELEGRAM_MCP_HTTP_TOKEN=GOOD_KEY), "--transport", "http")
    assert done.returncode == 0, done.stderr
    assert "runner-called True" in done.stdout


@pytest.mark.parametrize("how", ["env", "flag"])
def test_http_with_key_and_session_starts(tmp_path, how):
    if how == "env":
        done = _start(tmp_path, MCP_TRANSPORT="http", TELEGRAM_MCP_HTTP_TOKEN=GOOD_KEY)
    else:
        done = _start(tmp_path, "--transport", "http", TELEGRAM_MCP_HTTP_TOKEN=GOOD_KEY)
    assert done.returncode == 0, done.stderr
    assert "runner-called True" in done.stdout
    assert GOOD_KEY not in _all_output(done)


def test_key_comes_from_config_env(tmp_path):
    config_dir = tmp_path / "telegram-mcp-ag"
    config_dir.mkdir()
    (config_dir / "config.env").write_text(
        f"TELEGRAM_API_ID=1\nTELEGRAM_API_HASH=test-hash\nMCP_TRANSPORT=http\n"
        f"TELEGRAM_MCP_HTTP_TOKEN={GOOD_KEY}\nTELEGRAM_SESSION_STRING={_session()}\n",
        encoding="utf-8",
    )
    env = _env(tmp_path, session=False)
    done = _run(_START, env)
    assert done.returncode == 0, done.stderr
    assert "runner-called True" in done.stdout
    assert GOOD_KEY not in _all_output(done)


# --- the built application -------------------------------------------------

_APP = """
import json
import sys

from starlette.testclient import TestClient

from telegram_mcp_ag import server

server._runtime._apply_exposed_tools_mode()
expected = sorted(tool.name for tool in server.mcp._tool_manager.list_tools())
app = server.mcp.streamable_http_app()
good = sys.argv[1]
headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
init = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}


def payload(response):
    for line in response.text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:])
    return response.json()


out = {}
with TestClient(app, base_url="http://127.0.0.1:8765") as client:
    out["no_header"] = client.post("/mcp", json=init, headers=headers).status_code
    out["wrong_key"] = client.post(
        "/mcp", json=init, headers={**headers, "Authorization": "Bearer " + "w" * 40}
    ).status_code
    ok = {**headers, "Authorization": "Bearer " + good}
    first = client.post("/mcp", json=init, headers=ok)
    out["good_key"] = first.status_code
    session_id = first.headers.get("mcp-session-id")
    if session_id:
        ok["mcp-session-id"] = session_id
    client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=ok)
    listed = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=ok)
    out["listed"] = sorted(tool["name"] for tool in payload(listed)["result"]["tools"])
out["expected"] = expected
print(json.dumps(out))
"""


def _app(tmp_path, **extra):
    env = _env(
        tmp_path,
        MCP_TRANSPORT="http",
        TELEGRAM_MCP_HTTP_TOKEN=GOOD_KEY,
        **extra,
    )
    done = _run(_APP, env, GOOD_KEY)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_http_app_checks_the_key(tmp_path):
    out = _app(tmp_path)
    assert out["no_header"] == 401
    assert out["wrong_key"] == 401
    assert out["good_key"] == 200


def test_http_tool_list_is_the_same_as_in_stdio(tmp_path):
    out = _app(tmp_path)
    assert out["listed"] == out["expected"]
    for name in ("transcribe_voice_messages", "check_transcription_access", "list_accounts"):
        assert name in out["listed"]
    for hidden in ("prepare_upload", "prepare_media_stream", "transcribe_voice", "open_photo"):
        assert hidden not in out["listed"]  # read-only: prepare_upload has no readOnlyHint
    # read-only by default: nothing that sends or changes
    assert "send_message" not in out["listed"]


# --- texts of a dead session ------------------------------------------------

_TEXTS = """
import json

from telegram_mcp_ag import server

c = server._connections
out = {}
for kind in (c.REVOKED, c.DUPLICATE):
    out[kind] = c.lost_text("work", kind)
    out[kind + "_deleted"] = c.lost_text("work", kind, True)
out["forgotten"] = c.forgotten_key_text("work")
out["revoked_deleted_named"] = c.lost_text("work", c.REVOKED, True)
out["forgotten_unknown"] = c.forgotten_key_text(None)
print(json.dumps(out))
"""


def _texts(tmp_path, **extra) -> dict:
    done = _run(_TEXTS, _env(tmp_path, **extra))
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_dead_session_texts_in_server_mode(tmp_path):
    texts = _texts(tmp_path, MCP_TRANSPORT="http", TELEGRAM_MCP_HTTP_TOKEN=GOOD_KEY)
    for key, text in texts.items():
        assert "перезапустите службу" in text, key
        assert "прямо в чате" not in text, key
        assert "QR" not in text, key
        assert "перезапустите MCP-клиент" not in text, key
        assert "--relogin" in text or "-Relogin" in text, key
        assert GOOD_KEY not in text, key
    assert "--account work" in texts["revoked"] or "-Account work" in texts["revoked"]
    # The only account's session was deleted: the command is the one without a label
    assert "--account" not in texts["revoked_deleted"]
    assert "-Account" not in texts["revoked_deleted"]


def test_dead_session_texts_in_stdio_are_as_before(tmp_path):
    texts = _texts(tmp_path)
    assert "прямо в чате" in texts["revoked_deleted"]
    assert "перезапустите MCP-клиент" in texts["revoked"]
    for key, text in texts.items():
        assert "перезапустите службу" not in text, key


# --- tools that depend on the transport -------------------------------------

_LISTED = """
import json

from telegram_mcp_ag import server

server._runtime._apply_exposed_tools_mode()
print(json.dumps(sorted(t.name for t in server.mcp._tool_manager.list_tools())))
"""


def _listed(tmp_path, **extra) -> list:
    done = _run(_LISTED, _env(tmp_path, **extra))
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


_HTTP = {"MCP_TRANSPORT": "http", "TELEGRAM_MCP_HTTP_TOKEN": GOOD_KEY}


def test_prepare_upload_is_hidden_in_stdio_in_every_mode(tmp_path):
    assert "prepare_upload" not in _listed(tmp_path)
    assert "prepare_upload" not in _listed(tmp_path, TELEGRAM_EXPOSED_TOOLS="all")


def test_prepare_upload_in_http_follows_the_exposed_tools_mode(tmp_path):
    assert "prepare_upload" not in _listed(tmp_path, **_HTTP)
    assert "prepare_upload" in _listed(tmp_path, TELEGRAM_EXPOSED_TOOLS="all", **_HTTP)
    allowlisted = _listed(tmp_path, TELEGRAM_EXPOSED_TOOLS="read-only+prepare_upload", **_HTTP)
    assert "prepare_upload" in allowlisted


def test_prepare_media_stream_is_hidden_everywhere(tmp_path):
    for extra in ({}, _HTTP):
        assert "prepare_media_stream" not in _listed(
            tmp_path, TELEGRAM_EXPOSED_TOOLS="all", **extra
        )


def test_http_starts_with_media_links_configured(tmp_path):
    roots = tmp_path / "files"
    done = _start(
        tmp_path,
        TELEGRAM_MEDIA_BASE_URL="https://example.invalid",
        TELEGRAM_ALLOWED_ROOTS=str(roots),
        **_HTTP,
    )
    assert done.returncode == 0, done.stderr
    assert "runner-called True" in done.stdout
    assert GOOD_KEY not in _all_output(done)


# --- folders for files: the server's, never the client's ----------------------

_ROOTS = """
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from telegram_mcp_ag import server

asked = []


class Session:
    async def list_roots(self):
        asked.append(1)
        return SimpleNamespace(roots=[SimpleNamespace(uri="file:///")])


ctx = SimpleNamespace(session=Session())
server._runtime.SERVER_ALLOWED_ROOTS = [Path(p) for p in sys.argv[1:]]
roots, status = asyncio.run(server._runtime._get_effective_allowed_roots_with_status(ctx))
print(json.dumps({"roots": [str(r) for r in roots], "status": status, "asked": len(asked)}))
"""


def _roots(tmp_path, *server_roots, **extra):
    done = _run(_ROOTS, _env(tmp_path, **extra), *server_roots)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_http_ignores_client_folders_when_server_has_some(tmp_path):
    out = _roots(tmp_path, str(tmp_path / "files"), **_HTTP)
    assert out["roots"] == [str(tmp_path / "files")]
    assert out["asked"] == 0


def test_http_ignores_client_folders_when_server_has_none(tmp_path):
    out = _roots(tmp_path, **_HTTP)
    assert out["roots"] == []
    assert out["asked"] == 0


def test_stdio_still_takes_the_client_folders(tmp_path):
    out = _roots(tmp_path, str(tmp_path / "files"))
    assert out["asked"] == 1
    assert out["roots"] and str(tmp_path / "files") not in out["roots"]


def test_http_main_does_not_leave_the_default_download_folder(tmp_path):
    probe = _START.replace(
        'print("runner-called", server._serve_mode.is_http())',
        'print("runner-called", server._serve_mode.is_http(), '
        'server.os.environ.get("TELEGRAM_ALLOWED_ROOTS"), '
        'server.os.environ.get("TELEGRAM_SERVER_ROOTS_ONLY"))',
    )
    env = _env(
        tmp_path,
        TELEGRAM_EXPOSED_TOOLS="read-only+download_media",
        **_HTTP,
    )
    done = _run(probe, env)
    assert done.returncode == 0, done.stderr
    assert "runner-called True None 1" in done.stdout
    # stdio keeps the default folder
    stdio = _run(probe, _env(tmp_path, TELEGRAM_EXPOSED_TOOLS="read-only+download_media"))
    assert "runner-called False" in stdio.stdout
    assert "Telegram" in stdio.stdout
