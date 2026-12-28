"""Accounts are connected by the first call that needs them, one at a time.

Every check runs in a fresh interpreter with made-up sessions (importing the
server registers tools on a process-wide MCP instance). Upstream's
``_connect_authorized_client`` is replaced by a stand-in that counts and can
fail or wait, so nothing touches the network.
"""

import json
import os
import subprocess
import sys

import pytest
from telethon.crypto import AuthKey
from telethon.sessions import StringSession


def _session() -> str:
    session = StringSession()
    session.set_dc(2, "149.154.167.51", 443)
    session.auth_key = AuthKey(data=os.urandom(256))
    return session.save()


def _run(script: str, accounts=("WORK", "PERSONAL"), **extra_env: str):
    env = {k: v for k, v in os.environ.items() if not k.startswith("TELEGRAM_")}
    env.update(TELEGRAM_API_ID="1", TELEGRAM_API_HASH="test-hash")
    if accounts == ("",):
        env["TELEGRAM_SESSION_STRING"] = _session()
    else:
        for label in accounts:
            env[f"TELEGRAM_SESSION_STRING_{label}"] = _session()
    env.update(extra_env)
    done = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


# `connect_calls` records each attempt; `behaviour[label]` decides what it does:
# "ok", an exception instance to raise, or an asyncio.Event to wait for first.
_PREAMBLE = """
import asyncio, json, time
from telegram_mcp_ag import server, connections
from telegram_mcp import runtime, runner
from telegram_mcp.tools import chats
runtime._apply_exposed_tools_mode()

connect_calls = []
behaviour = {}
released = []


class FakeLock:
    def __init__(self, label):
        self.label = label
    def release(self):
        released.append(self.label)


async def fake_connect(label, client):
    connect_calls.append(label)
    runner._session_locks[label] = FakeLock(label)
    action = behaviour.get(label, "ok")
    if isinstance(action, asyncio.Event):
        await action.wait()
    elif isinstance(action, BaseException):
        raise action


runner._connect_authorized_client = fake_connect

disconnected = []
for _label, _client in runtime.clients.items():
    async def _disconnect(_l=_label):
        disconnected.append(_l)
    async def _dialogs(_l=_label):
        return []
    _client.disconnect = _disconnect
    _client.get_dialogs = _dialogs

reached = []
def fake_get_client(account=None):
    reached.append(account)
    raise RuntimeError("stop")
chats.get_client = fake_get_client


def tool(name):
    return runtime.mcp._tool_manager._tools[name]
"""


def test_nothing_is_connected_at_startup_and_shutdown_cleans_up_all_clients():
    script = (
        _PREAMBLE
        + """
async def no_serve(transport):
    return None
runner._serve = no_serve

# A lock left registered by an earlier connection must be freed on the way out.
runner._session_locks["work"] = FakeLock("work")

async def main():
    await runner._main()

try:
    asyncio.run(main())
except SystemExit:
    pass
print(json.dumps({
    "connect_calls": connect_calls,
    "disconnected": sorted(disconnected),
    "released": released,
    "locks_left": list(runner._session_locks),
}))
"""
    )
    for accounts in (("WORK", "PERSONAL"), ("",)):
        result = _run(script, accounts=accounts)
        assert result["connect_calls"] == [], accounts
        assert result["disconnected"] == sorted(
            ["work", "personal"] if len(accounts) == 2 else ["default"]
        ), accounts
        assert result["locks_left"] == [], accounts
        assert result["released"] == ["work"], accounts


def test_first_call_connects_only_the_account_it_names():
    script = (
        _PREAMBLE
        + """
out = asyncio.run(tool("get_chats").fn(account="work"))
print(json.dumps({"connect_calls": connect_calls, "reached": reached}))
"""
    )
    result = _run(script)
    assert result["connect_calls"] == ["work"]
    assert result["reached"] == ["work"]


def test_parallel_calls_connect_the_account_once_and_later_ones_reuse_it():
    script = (
        _PREAMBLE
        + """
gate = asyncio.Event()
behaviour["work"] = gate

async def main():
    calls = [asyncio.ensure_future(connections.ensure_account_ready("work")) for _ in range(5)]
    await asyncio.sleep(0.05)
    gate.set()
    answers = await asyncio.gather(*calls)
    again = await connections.ensure_account_ready("work")
    return answers, again

answers, again = asyncio.run(main())
print(json.dumps({"connect_calls": connect_calls, "answers": answers, "again": again}))
"""
    )
    result = _run(script)
    assert result["connect_calls"] == ["work"]
    assert result["answers"] == [None] * 5 and result["again"] is None


def test_cancelling_a_call_does_not_break_the_connection_others_wait_for():
    script = (
        _PREAMBLE
        + """
gate = asyncio.Event()
behaviour["work"] = gate

async def main():
    first = asyncio.ensure_future(connections.ensure_account_ready("work"))
    second = asyncio.ensure_future(connections.ensure_account_ready("work"))
    await asyncio.sleep(0.05)
    first.cancel()
    await asyncio.sleep(0.05)
    gate.set()
    return await second, first.cancelled(), await connections.ensure_account_ready("work")

second, first_cancelled, again = asyncio.run(main())
print(json.dumps({"connect_calls": connect_calls, "second": second,
                  "first_cancelled": first_cancelled, "again": again, "released": released}))
"""
    )
    result = _run(script)
    assert result["first_cancelled"] is True
    assert result["connect_calls"] == ["work"]
    assert result["second"] is None and result["again"] is None
    assert result["released"] == []


def test_a_call_that_gives_up_waiting_leaves_the_connection_running():
    script = (
        _PREAMBLE
        + """
connections.CONNECT_WAIT_SECONDS = 0.05
gate = asyncio.Event()
behaviour["work"] = gate

async def main():
    slow = await connections.ensure_account_ready("work")
    gate.set()
    await asyncio.sleep(0.05)
    return slow, await connections.ensure_account_ready("work")

slow, later = asyncio.run(main())
print(json.dumps({"connect_calls": connect_calls, "slow": slow, "later": later}))
"""
    )
    result = _run(script)
    assert "`work`" in result["slow"] and "дольше обычного" in result["slow"]
    assert result["later"] is None
    assert result["connect_calls"] == ["work"]


def test_failed_account_answers_about_itself_frees_its_lock_and_spares_the_others():
    script = (
        _PREAMBLE
        + """
behaviour["work"] = runner._NotAuthorized("not authorized")

async def main():
    work = await tool("get_chats").fn(account="work")
    personal = await tool("get_chats").fn(account="personal")
    work_again = await tool("get_chats").fn(account="work")
    return work, personal, work_again

work, personal, work_again = asyncio.run(main())
print(json.dumps({
    "work": work, "personal": personal, "work_again": work_again,
    "connect_calls": connect_calls, "released": released, "disconnected": disconnected,
    "locks": sorted(runner._session_locks), "reached": reached,
}))
"""
    )
    result = _run(script)
    assert "`work`" in result["work"] and "отозвана" in result["work"]
    assert "account work" in result["work"] or "Account work" in result["work"]
    assert result["work_again"] == result["work"]
    # the revoked session is final: no second attempt
    assert result["connect_calls"] == ["work", "personal"]
    assert result["released"] == ["work"] and result["disconnected"] == ["work"]
    assert result["locks"] == ["personal"]
    assert result["reached"] == ["personal"]
    assert "отозвана" not in result["personal"] and "`work`" not in result["personal"]


def test_transient_failure_is_retried_only_after_the_pause():
    script = (
        _PREAMBLE
        + """
behaviour["work"] = ConnectionError("no route")

async def main():
    first = await connections.ensure_account_ready("work")
    soon = await connections.ensure_account_ready("work")
    attempts_before = len(connect_calls)
    behaviour["work"] = "ok"
    connections.RETRY_AFTER_SECONDS = 0
    later = await connections.ensure_account_ready("work")
    return first, soon, attempts_before, later

first, soon, attempts_before, later = asyncio.run(main())
print(json.dumps({"first": first, "soon": soon, "attempts_before": attempts_before,
                  "later": later, "connect_calls": connect_calls, "released": released}))
"""
    )
    result = _run(script)
    assert "`work`" in result["first"] and "позже" in result["first"]
    assert result["soon"] == result["first"]
    assert result["attempts_before"] == 1
    assert result["later"] is None and result["connect_calls"] == ["work", "work"]
    assert result["released"] == ["work"]  # the failed attempt's lock, not the good one


def test_session_lock_held_by_another_copy_is_not_final():
    script = (
        _PREAMBLE
        + """
behaviour["work"] = runner.SessionLockError("held")
asyncio.run(connections.ensure_account_ready("work"))
print(json.dumps({"final": connections.failure("work").final}))
"""
    )
    assert _run(script)["final"] is False


def test_client_that_logged_in_through_the_chat_is_not_connected_again():
    script = (
        _PREAMBLE
        + """
async def main():
    await server._activate_reading_tools()
    return await connections.ensure_account_ready("default")

answer = asyncio.run(main())
print(json.dumps({"answer": answer, "connect_calls": connect_calls}))
"""
    )
    result = _run(script, accounts=())
    assert result["answer"] is None and result["connect_calls"] == []


def test_enabling_the_incoming_feed_connects_all_accounts_and_names_the_failed():
    script = (
        _PREAMBLE
        + """
behaviour["work"] = runner._NotAuthorized("not authorized")
seen = []

async def original(settle_ms=6000):
    seen.append(settle_ms)
    return json.dumps({"enabled": True})

server._feed_original = original
out = asyncio.run(tool("enable_incoming_feed").fn(settle_ms=1000))
print(json.dumps({"out": json.loads(out), "seen": seen, "connect_calls": sorted(connect_calls)}))
"""
    )
    result = _run(script, TELEGRAM_EXPOSED_TOOLS="all")
    assert result["connect_calls"] == ["personal", "work"]
    assert result["seen"] == [1000]
    assert result["out"]["enabled"] is True
    assert list(result["out"]["unavailable_accounts"]) == ["work"]


def test_feed_with_every_account_up_returns_upstreams_answer_untouched():
    script = (
        _PREAMBLE
        + """
async def original(settle_ms=6000):
    return json.dumps({"enabled": True})

server._feed_original = original
print(json.dumps({"out": asyncio.run(tool("enable_incoming_feed").fn())}))
"""
    )
    result = _run(script, TELEGRAM_EXPOSED_TOOLS="all")
    assert json.loads(result["out"]) == {"enabled": True}


def test_upstream_names_this_package_relies_on_are_still_there():
    # `runner` is imported before the server: the server assigns `_connect_or_skip`
    # itself, which would hide an upstream rename.
    script = """
import inspect, json
from telegram_mcp import runtime, runner

missing = []
def need(ok, what):
    if not ok:
        missing.append(what)

need(callable(getattr(runner, "_connect_or_skip", None)), "runner._connect_or_skip")
need("_connect_or_skip" in inspect.getsource(runner._main), "runner._main calls _connect_or_skip")
connect = getattr(runner, "_connect_authorized_client", None)
need(callable(connect) and list(inspect.signature(connect).parameters) == ["label", "client"],
     "runner._connect_authorized_client(label, client)")
need(isinstance(getattr(runner, "_session_locks", None), dict), "runner._session_locks")
need(isinstance(getattr(runner, "_NotAuthorized", None), type), "runner._NotAuthorized")
need(isinstance(getattr(runner, "SessionLockError", None), type), "runner.SessionLockError")
need(runner.clients is runtime.clients, "runner.clients is runtime.clients")
need(isinstance(getattr(runtime, "clients", None), dict), "runtime.clients")
need(isinstance(getattr(runtime, "OPTIONAL_ACCOUNTS", None), set), "runtime.OPTIONAL_ACCOUNTS")
need(isinstance(getattr(runtime.mcp._tool_manager, "_tools", None), dict),
     "mcp._tool_manager._tools")
runtime._apply_exposed_tools_mode()
need("enable_incoming_feed" in runtime.mcp._tool_manager._tools, "tool enable_incoming_feed")
print(json.dumps({"missing": missing}))
"""
    result = _run(script, TELEGRAM_EXPOSED_TOOLS="all")
    assert result["missing"] == [], (
        "Upstream no longer has names the lazy connection relies on (connections.py, "
        "server.py): " + ", ".join(result["missing"]) + ". Read the upstream diff before "
        "bumping the SHA in pyproject.toml."
    )


def test_optional_account_that_never_logged_in_is_dropped_like_upstream_did():
    script = (
        _PREAMBLE
        + """
runtime.OPTIONAL_ACCOUNTS.add("work")
behaviour["work"] = runner._NotAuthorized("not authorized")
first = asyncio.run(connections.ensure_account_ready("work"))
print(json.dumps({"first": first, "labels": list(runtime.clients),
                  "failure": connections.failure("work") is not None}))
"""
    )
    result = _run(script)
    assert result["labels"] == ["personal"] and result["failure"] is False
    assert "`work`" in result["first"]


_FOLDERS = """
from telegram_mcp import folder_allowlist
refreshed = []
refresh_failure = []

async def fake_refresh(label, client):
    refreshed.append([label, client is runtime.clients[label]])
    if refresh_failure:
        raise refresh_failure[0]

folder_allowlist.refresh = fake_refresh
"""


def test_folders_are_read_after_the_lazy_connection_when_they_are_configured():
    script = (
        _PREAMBLE
        + _FOLDERS
        + """
out = asyncio.run(connections.ensure_account_ready("work"))
print(json.dumps({"answer": out, "refreshed": refreshed, "ready": connections.is_ready("work")}))
"""
    )
    result = _run(script, TELEGRAM_ALLOWED_FOLDERS="3")
    assert result == {"answer": None, "refreshed": [["work", True]], "ready": True}


def test_folders_are_not_read_without_the_setting():
    script = (
        _PREAMBLE
        + _FOLDERS
        + """
out = asyncio.run(connections.ensure_account_ready("work"))
print(json.dumps({"answer": out, "refreshed": refreshed}))
"""
    )
    result = _run(script)
    assert result == {"answer": None, "refreshed": []}


def test_a_failed_folder_read_does_not_break_the_connection():
    script = (
        _PREAMBLE
        + _FOLDERS
        + """
refresh_failure.append(RuntimeError("boom"))
out = asyncio.run(connections.ensure_account_ready("work"))
print(json.dumps({
    "answer": out,
    "refreshed": refreshed,
    "ready": connections.is_ready("work"),
    "allowed": sorted(folder_allowlist.allowed_chat_ids("work")),
}))
"""
    )
    result = _run(script, TELEGRAM_ALLOWED_FOLDERS="3")
    assert result["answer"] is None
    assert result["ready"] is True
    assert result["refreshed"] == [["work", True]]
    # Fail closed: nothing is let through by a folder.
    assert result["allowed"] == []


def test_start_with_folders_connects_no_client_and_allows_no_folder_chat():
    script = (
        _PREAMBLE
        + """
from telegram_mcp import folder_allowlist
async def no_serve(transport):
    return None
runner._serve = no_serve
try:
    asyncio.run(runner._main())
except SystemExit:
    pass
print(json.dumps({
    "connect_calls": connect_calls,
    "allowed": sorted(folder_allowlist.allowed_chat_ids("work")),
}))
"""
    )
    result = _run(script, TELEGRAM_ALLOWED_FOLDERS="3")
    assert result == {"connect_calls": [], "allowed": []}


_REAL_FOLDERS = """
from telethon import TelegramClient, types
from telethon.errors import FloodWaitError
from telegram_mcp import folder_allowlist

requests = []
outcomes = []   # an exception to raise, or "ok"
thresholds = []

def folder_with_chat():
    return types.DialogFilter(
        id=3, title=types.TextWithEntities("x", []), pinned_peers=[],
        include_peers=[types.InputPeerChat(5)], exclude_peers=[],
    )

async def fake_call(self, request, *args, **kwargs):
    if type(request).__name__ != "GetDialogFiltersRequest":
        return types.User(id=1, first_name="x")  # the profile lookup after connecting
    requests.append(type(request).__name__)
    thresholds.append(self.flood_sleep_threshold)
    outcome = outcomes.pop(0) if outcomes else "ok"
    if outcome != "ok":
        raise outcome
    return types.messages.DialogFilters(filters=[folder_with_chat()], tags_enabled=False)

TelegramClient.__call__ = fake_call

def handlers(client):
    return [h for h in client.list_event_handlers() if h[1].__class__.__name__ == "Raw"]

# What a tool call does: connect (or retry the folders), then check the chat.
async def call(label="work"):
    await connections.ensure_account_ready(label)
    return sorted(folder_allowlist.allowed_chat_ids(label))

folder_allowlist._REFRESH_MIN_INTERVAL = 0.2
"""


def test_login_in_the_chat_attaches_one_folder_handler_and_reads_the_folders():
    script = (
        _PREAMBLE
        + _REAL_FOLDERS
        + """
async def main():
    await server._activate_reading_tools()
    client = runtime.clients["default"]
    out = {
        "handlers": len(handlers(client)),
        "allowed": await call("default"),
        "ready": connections.is_ready("default"),
    }
    await asyncio.sleep(0.4)  # long enough for a stray retry to show up
    out["requests"] = requests
    return out

print(json.dumps(asyncio.run(main())))
"""
    )
    result = _run(script, accounts=(), TELEGRAM_ALLOWED_FOLDERS="3")
    assert result["handlers"] == 1
    assert result["allowed"] == [-5]
    assert result["requests"] == ["GetDialogFiltersRequest"]
    assert result["ready"] is True


def test_a_folder_read_that_fails_at_the_login_in_the_chat_is_retried():
    script = (
        _PREAMBLE
        + _REAL_FOLDERS
        + """
outcomes.append(ConnectionError("network"))

async def main():
    await server._activate_reading_tools()
    out = {"at_login": sorted(folder_allowlist._members["default"])}
    await asyncio.sleep(0.3)
    out["next_call"] = await call("default")
    out["requests"] = len(requests)
    return out

print(json.dumps(asyncio.run(main())))
"""
    )
    assert _run(script, accounts=(), TELEGRAM_ALLOWED_FOLDERS="3") == {
        "at_login": [],
        "next_call": [-5],
        "requests": 2,
    }


def test_activating_twice_does_not_attach_a_second_folder_handler():
    script = (
        _PREAMBLE
        + _REAL_FOLDERS
        + """
async def main():
    await server._activate_reading_tools()
    await server._activate_reading_tools()
    return len(handlers(runtime.clients["default"]))

print(json.dumps({"handlers": asyncio.run(main())}))
"""
    )
    assert _run(script, accounts=(), TELEGRAM_ALLOWED_FOLDERS="3")["handlers"] == 1


def test_lazy_connection_reads_folders_and_adds_no_second_handler():
    script = (
        _PREAMBLE
        + _REAL_FOLDERS
        + """
# Upstream's install at start attached the handler (no connection needed).
client = runtime.clients["work"]
asyncio.run(folder_allowlist.install("work", client))
requests.clear()
asyncio.run(connections.ensure_account_ready("work"))
print(json.dumps({
    "handlers": len(handlers(client)),
    "requests": requests,
    "allowed": sorted(folder_allowlist.allowed_chat_ids("work")),
}))
"""
    )
    result = _run(script, TELEGRAM_ALLOWED_FOLDERS="3")
    assert result["handlers"] == 1
    assert result["requests"] == ["GetDialogFiltersRequest"]
    assert result["allowed"] == [-5]


def test_a_failed_folder_read_recovers_with_one_more_request():
    script = (
        _PREAMBLE
        + _REAL_FOLDERS
        + """
outcomes.append(ConnectionError("network"))

async def main():
    out = {"first": await call()}
    # The check above made upstream schedule its retry. The gap is over, but ours
    # must not start next to it, however many calls come.
    folder_allowlist._refresh_not_before["work"] = 0.0
    await call()  # nothing has yielded yet: the retry is scheduled, not started
    await asyncio.gather(*(call() for _ in range(5)))
    await asyncio.sleep(0.4)
    out["later"] = await call()
    await asyncio.sleep(0.4)
    out["requests"] = len(requests)
    return out

print(json.dumps(asyncio.run(main())))
"""
    )
    assert _run(script, TELEGRAM_ALLOWED_FOLDERS="3") == {
        "first": [],
        "later": [-5],
        "requests": 2,
    }


def test_the_call_after_a_failed_folder_read_already_gets_the_chats():
    # Upstream's own retry starts from the check that has just refused the chat; ours
    # runs before the call, so the call is not wasted.
    script = (
        _PREAMBLE
        + _REAL_FOLDERS
        + """
outcomes.append(ConnectionError("network"))

async def main():
    await connections.ensure_account_ready("work")  # connected, no chat checked yet
    await connections.ensure_account_ready("work")  # inside the gap: no request
    out = {"in_gap": len(requests)}
    await asyncio.sleep(0.3)
    out["next_call"] = await call()
    out["requests"] = len(requests)
    return out

print(json.dumps(asyncio.run(main())))
"""
    )
    assert _run(script, TELEGRAM_ALLOWED_FOLDERS="3") == {
        "in_gap": 1,
        "next_call": [-5],
        "requests": 2,
    }


def test_a_network_that_stays_down_causes_no_storm_of_folder_reads():
    script = (
        _PREAMBLE
        + _REAL_FOLDERS
        + """
outcomes.extend(ConnectionError("network") for _ in range(1000))

async def main():
    started = time.monotonic()
    while time.monotonic() - started < 1.0:
        await asyncio.gather(*(call() for _ in range(5)))
        await asyncio.sleep(0.01)
    elapsed = time.monotonic() - started
    out = {"in_pace": 2 <= len(requests) <= elapsed / 0.2 + 1}
    outcomes.clear()  # the network is back
    await asyncio.sleep(0.5)
    out["recovered"] = await call()
    return out

print(json.dumps(asyncio.run(main())))
"""
    )
    assert _run(script, TELEGRAM_ALLOWED_FOLDERS="3") == {"in_pace": True, "recovered": [-5]}


def test_a_flood_wait_in_the_folder_read_is_waited_out_and_the_threshold_is_never_touched():
    script = (
        _PREAMBLE
        + _REAL_FOLDERS
        + """
client = runtime.clients["work"]
client.flood_sleep_threshold = 60
outcomes.append(FloodWaitError(request=None, capture=2))

async def main():
    out = {"first": await call()}
    started = time.monotonic()
    for _ in range(5):
        await call()
    out["calls_not_held"] = time.monotonic() - started < 0.5
    await asyncio.sleep(1)
    await call()
    out["requests_during_the_wait"] = len(requests)
    await asyncio.sleep(1.3)
    out["after_the_wait"] = await call()
    out["thresholds"] = thresholds
    out["threshold_after"] = client.flood_sleep_threshold
    return out

print(json.dumps(asyncio.run(main())))
"""
    )
    assert _run(script, TELEGRAM_ALLOWED_FOLDERS="3") == {
        "first": [],
        "calls_not_held": True,
        "requests_during_the_wait": 1,
        "after_the_wait": [-5],
        "thresholds": [60, 60],
        "threshold_after": 60,
    }


# A read that hangs (Telethon sleeping through a FloodWait): the call must not.
_HANGING = """
gate = asyncio.Event()
_ok_call = TelegramClient.__call__

async def hanging_call(self, request, *args, **kwargs):
    if type(request).__name__ == "GetDialogFiltersRequest":
        await gate.wait()
    return await _ok_call(self, request, *args, **kwargs)

TelegramClient.__call__ = hanging_call
connections.FOLDERS_WAIT_SECONDS = 0.3
"""


def test_a_hanging_folder_read_does_not_hold_the_connection_and_opens_the_chats_when_it_ends():
    script = (
        _PREAMBLE
        + _REAL_FOLDERS
        + _HANGING
        + """
async def main():
    out = {}
    started = time.monotonic()
    out["answer"] = await connections.ensure_account_ready("work")
    out["waited"] = time.monotonic() - started
    out["ready"] = connections.is_ready("work")
    out["allowed_during"] = sorted(folder_allowlist.allowed_chat_ids("work"))
    # A later call does not wait for the read that is still hanging.
    started = time.monotonic()
    await connections.ensure_account_ready("work")
    out["second_waited"] = time.monotonic() - started
    task = connections._folder_tasks["work"]
    gate.set()
    await task
    out["allowed_after"] = sorted(folder_allowlist.allowed_chat_ids("work"))
    await asyncio.sleep(0.4)
    out["requests"] = len(requests)
    return out

print(json.dumps(asyncio.run(main())))
"""
    )
    result = _run(script, TELEGRAM_ALLOWED_FOLDERS="3")
    assert result["answer"] is None and result["ready"] is True
    assert result["waited"] < 3 and result["second_waited"] < 0.2
    assert result["allowed_during"] == [] and result["allowed_after"] == [-5]
    assert result["requests"] == 1


def test_cancelling_the_waiting_call_does_not_cancel_the_folder_read():
    script = (
        _PREAMBLE
        + _REAL_FOLDERS
        + _HANGING
        + """
connections.FOLDERS_WAIT_SECONDS = 30

async def main():
    client = runtime.clients["work"]
    waiter = asyncio.ensure_future(connections.load_folders("work", client))
    await asyncio.sleep(0.2)
    task = connections._folder_tasks["work"]
    waiter.cancel()
    try:
        await waiter
    except asyncio.CancelledError:
        pass
    out = {"cancelled_early": task.cancelled(), "done_early": task.done()}
    gate.set()
    await task
    out["allowed"] = sorted(folder_allowlist.allowed_chat_ids("work"))
    out["requests"] = len(requests)
    return out

print(json.dumps(asyncio.run(main())))
"""
    )
    result = _run(script, TELEGRAM_ALLOWED_FOLDERS="3")
    assert result == {
        "cancelled_early": False,
        "done_early": False,
        "allowed": [-5],
        "requests": 1,
    }


def test_parallel_calls_share_one_folder_read_per_account():
    script = (
        _PREAMBLE
        + _REAL_FOLDERS
        + _HANGING
        + """
async def main():
    client = runtime.clients["work"]
    calls = [asyncio.ensure_future(connections.load_folders("work", client)) for _ in range(4)]
    await asyncio.sleep(0.1)
    tasks = {id(connections._folder_tasks["work"])}
    for _ in range(3):
        connections._start_folders("work", client, False)
        tasks.add(id(connections._folder_tasks["work"]))
    gate.set()
    await asyncio.gather(*calls)
    return {"tasks": len(tasks), "requests": len(requests)}

print(json.dumps(asyncio.run(main())))
"""
    )
    assert _run(script, TELEGRAM_ALLOWED_FOLDERS="3") == {"tasks": 1, "requests": 1}


def test_a_folder_update_during_the_read_makes_one_follow_up_and_opens_the_chats():
    script = (
        _PREAMBLE
        + _REAL_FOLDERS
        + _HANGING
        + """
async def main():
    client = runtime.clients["work"]
    await connections.ensure_account_ready("work")   # the read hangs, the call goes on
    for _ in range(3):                               # updates arrive meanwhile
        await folder_allowlist.refresh("work", client)
    await call()
    gate.set()
    await asyncio.sleep(0.6)
    out = {"allowed": await call()}
    await asyncio.sleep(0.4)
    out["requests"] = len(requests)
    return out

print(json.dumps(asyncio.run(main())))
"""
    )
    assert _run(script, TELEGRAM_ALLOWED_FOLDERS="3") == {"allowed": [-5], "requests": 2}


# How a read gets cut off: Telethon cancels the pending request when the client is
# disconnected (a forced reconnect), and the handlers of updates that are running.
_INTERRUPTIONS = {
    "our_read_loses_its_request": """
    outcomes.append(asyncio.CancelledError())
    await connections.ensure_account_ready("work")
""",
    "upstream_retry_loses_its_request": """
    outcomes.extend([ConnectionError("network"), asyncio.CancelledError()])
    await call()
    await asyncio.sleep(0.3)
    assert len(requests) == 2
""",
    "update_handler_is_cancelled": """
    assert await call() == [-5]
    gate.clear()
    update = asyncio.ensure_future(folder_allowlist.refresh("work", runtime.clients["work"]))
    await asyncio.sleep(0.3)
    update.cancel()
    await asyncio.wait({update})
    assert update.cancelled()
    gate.set()
""",
}


@pytest.mark.parametrize("retried_by", ["our_retry", "upstream_check"])
@pytest.mark.parametrize("interruption", sorted(_INTERRUPTIONS))
def test_a_folder_read_that_was_cut_off_does_not_leave_the_account_closed(
    interruption, retried_by
):
    script = (
        _PREAMBLE
        + _REAL_FOLDERS
        + _HANGING
        + """
async def main():
    gate.set()
"""
        + _INTERRUPTIONS[interruption]
        + f"""
    before = len(requests)
    out = {{"closed": sorted(folder_allowlist._members["work"])}}
    await asyncio.sleep(0.3)
    if {retried_by == "our_retry"}:
        await connections.ensure_account_ready("work")
    else:
        folder_allowlist.allowed_chat_ids("work")
        await asyncio.sleep(0.3)
    out["reopened"] = sorted(folder_allowlist.allowed_chat_ids("work"))
    await asyncio.sleep(0.3)
    out["requests"] = len(requests) - before
    return out

print(json.dumps(asyncio.run(main())))
"""
    )
    assert _run(script, TELEGRAM_ALLOWED_FOLDERS="3") == {
        "closed": [],
        "reopened": [-5],
        "requests": 1,
    }


def test_connecting_while_upstream_retries_the_startup_read_waits_for_the_folders():
    # At start nothing is connected, so upstream's read fails, and a check made for
    # another account schedules its retry. The connection must still end with the
    # folders loaded, not just with a follow-up queued.
    script = (
        _PREAMBLE
        + _REAL_FOLDERS
        + """
outcomes.append(ConnectionError("Cannot send requests while disconnected"))

async def main():
    await folder_allowlist.install("work", runtime.clients["work"])
    folder_allowlist.allowed_chat_ids(None)
    await asyncio.sleep(0.05)
    assert folder_allowlist._refreshing["work"] and len(requests) == 1
    out = {"first_call": await call()}
    await asyncio.sleep(0.4)
    out["requests"] = len(requests)
    return out

print(json.dumps(asyncio.run(main())))
"""
    )
    assert _run(script, TELEGRAM_ALLOWED_FOLDERS="3") == {"first_call": [-5], "requests": 2}


def test_folders_are_not_retried_without_the_setting():
    script = (
        _PREAMBLE
        + _REAL_FOLDERS
        + """
asyncio.run(connections.ensure_account_ready("work"))
asyncio.run(connections.ensure_account_ready("work"))
print(json.dumps({"requests": requests}))
"""
    )
    assert _run(script)["requests"] == []


def test_login_in_the_chat_still_gets_the_folder_handler_while_a_read_is_running():
    script = (
        _PREAMBLE
        + _REAL_FOLDERS
        + _HANGING
        + """
async def main():
    client = runtime.clients["work"]
    first = asyncio.ensure_future(connections.load_folders("work", client))
    await asyncio.sleep(0.1)
    running = connections._folder_tasks["work"]
    # The read is already running: install must not start a second one, but it
    # still owes the handler of folder updates.
    second = asyncio.ensure_future(connections.load_folders("work", client, install=True))
    third = asyncio.ensure_future(connections.load_folders("work", client, install=True))
    await asyncio.sleep(0.1)
    same_task = connections._folder_tasks["work"] is running
    out = {"handlers": len(handlers(client)), "same_task": same_task}
    gate.set()
    await asyncio.gather(first, second, third)
    out["requests"] = len(requests)
    return out

print(json.dumps(asyncio.run(main())))
"""
    )
    assert _run(script, TELEGRAM_ALLOWED_FOLDERS="3") == {
        "handlers": 1,
        "same_task": True,
        "requests": 1,
    }
