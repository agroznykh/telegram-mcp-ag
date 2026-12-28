"""Which account a call goes to: the only one, the default one, or a question.

Each check runs in a fresh interpreter with made-up sessions (importing the
server registers tools on a process-wide MCP instance). Tools are replaced by
recording stand-ins, so nothing touches the network.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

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


# Replaces get_client in the modules that hold the tools, so a call records the
# account it reached and stops there.
_PREAMBLE = """
import asyncio, json
from telegram_mcp_ag import server
from telegram_mcp import runtime
from telegram_mcp.tools import chats, events
runtime._apply_exposed_tools_mode()

# The account is connected before a call; here that connection is a no-op.
from telegram_mcp import runner
async def connected(label, client):
    return None
runner._connect_authorized_client = connected

reached = []
def fake_get_client(account=None):
    reached.append(account)
    raise RuntimeError("stop")
chats.get_client = fake_get_client
events.get_client = fake_get_client

def tool(name):
    return runtime.mcp._tool_manager._tools[name]

def call(name, **kwargs):
    reached.clear()
    out = asyncio.run(tool(name).fn(**kwargs))
    return {"out": out if isinstance(out, str) and "CHAT-ERR" not in out else None,
            "reached": list(reached)}
"""


def test_default_account_is_used_when_none_is_given():
    result = _run(
        _PREAMBLE + "print(json.dumps(call('get_chats')))",
        TELEGRAM_DEFAULT_ACCOUNT="personal",
    )
    assert result["reached"] == ["personal"]


def test_changing_tool_ignores_the_default_and_asks_for_the_account():
    script = (
        _PREAMBLE
        + """
from telegram_mcp.tools import messages
messages.get_client = fake_get_client
print(json.dumps({
    "no_account": call('send_message', chat_id=1, message='hi'),
    "named": call('send_message', chat_id=1, message='hi', account='Work'),
}))
"""
    )
    result = _run(script, TELEGRAM_EXPOSED_TOOLS="all", TELEGRAM_DEFAULT_ACCOUNT="personal")
    assert result["no_account"]["reached"] == []
    assert "`work`" in result["no_account"]["out"]
    assert result["named"]["reached"] == ["work"]


def test_changing_tool_with_a_single_account_needs_no_account_argument():
    script = (
        _PREAMBLE
        + """
from telegram_mcp.tools import messages
messages.get_client = fake_get_client
print(json.dumps(call('send_message', chat_id=1, message='hi')))
"""
    )
    result = _run(script, accounts=("",), TELEGRAM_EXPOSED_TOOLS="all")
    assert result["reached"] == ["default"]


def test_default_account_spelling_is_folded_to_the_canonical_label():
    result = _run(
        _PREAMBLE + "print(json.dumps(call('get_chats')))",
        TELEGRAM_DEFAULT_ACCOUNT=" Personal ",
    )
    assert result["reached"] == ["personal"]


def test_question_when_there_is_no_default_and_several_accounts():
    result = _run(_PREAMBLE + "print(json.dumps(call('get_chats')))")
    assert result["reached"] == []
    assert "`work`" in result["out"] and "`personal`" in result["out"]
    assert "account" in result["out"]


def test_blank_default_counts_as_not_set():
    result = _run(
        _PREAMBLE + "print(json.dumps(call('get_chats')))", TELEGRAM_DEFAULT_ACCOUNT="  "
    )
    assert result["reached"] == [] and result["out"]


def test_default_naming_a_missing_account_is_ignored():
    result = _run(
        _PREAMBLE + "print(json.dumps(call('get_chats')))", TELEGRAM_DEFAULT_ACCOUNT="ghost"
    )
    assert result["reached"] == [] and "`work`" in result["out"]


def test_explicit_account_wins_over_the_default():
    result = _run(
        _PREAMBLE + "print(json.dumps(call('get_chats', account='Work')))",
        TELEGRAM_DEFAULT_ACCOUNT="personal",
    )
    assert result["reached"] == ["work"]


def test_unknown_account_gets_a_text_naming_the_real_ones():
    result = _run(_PREAMBLE + "print(json.dumps(call('get_chats', account='ghost')))")
    assert result["reached"] == []
    assert "`ghost`" in result["out"]
    assert "`work`" in result["out"] and "`personal`" in result["out"]


def test_single_account_needs_no_account_argument():
    result = _run(_PREAMBLE + "print(json.dumps(call('get_chats')))", accounts=("",))
    assert result["reached"] == ["default"]


def test_single_account_ignores_the_default_setting():
    result = _run(
        _PREAMBLE + "print(json.dumps(call('get_chats')))",
        accounts=("",),
        TELEGRAM_DEFAULT_ACCOUNT="ghost",
    )
    assert result["reached"] == ["default"]


def test_wait_tools_follow_the_same_selection():
    script = (
        _PREAMBLE
        + """
res = {}
for name in ("wait_for_new_message", "wait_for_settled_message", "wait_for_chat_message"):
    res[name] = call(name, chat_id="somebody")
print(json.dumps(res))
"""
    )
    asked = _run(script)
    for name in ("wait_for_new_message", "wait_for_settled_message", "wait_for_chat_message"):
        assert asked[name]["reached"] == [], name
        assert "`work`" in asked[name]["out"], name

    defaulted = _run(script, TELEGRAM_DEFAULT_ACCOUNT="work")
    for name in ("wait_for_new_message", "wait_for_settled_message", "wait_for_chat_message"):
        assert defaulted[name]["reached"] == ["work"], name


def test_waiting_in_a_group_reads_only_the_selected_account_unless_asked_to_share():
    # Both accounts have received a message of the same group.
    script = """
import asyncio, json
from telegram_mcp_ag import server
from telegram_mcp import runtime, runner
from telegram_mcp.tools import events
runtime._apply_exposed_tools_mode()

connected = []
async def connect(label, client):
    connected.append(label)
runner._connect_authorized_client = connect

def fill():
    events._pending_group_msgs.clear()
    for label, message_id in (("personal", 1), ("work", 2)):
        events._pending_group_msgs[(label, -5)] = [{"message_id": message_id, "text": label}]

async def wait(**kwargs):
    out = await runtime.mcp._tool_manager._tools["wait_for_chat_message"].fn(
        chat_id=-5, timeout=0.1, **kwargs
    )
    try:
        return json.loads(out)
    except ValueError:
        return out

async def main():
    res = {}
    fill()
    res["asked"] = await wait()
    res["asked_shared"] = await wait(shared_queue=True)
    res["connected_by_questions"] = list(connected)
    res["work"] = await wait(account="Work")
    res["work_again"] = await wait(account="work")
    res["left"] = sorted(label for label, _ in events._pending_group_msgs)
    fill()
    shared = [await wait(account="work", shared_queue=True) for _ in range(2)]
    res["shared"] = sorted(hit["account"] for hit in shared)
    res["connected"] = connected
    return res

print(json.dumps(asyncio.run(main())))
"""
    result = _run(script)
    assert "`work`" in result["asked"] and "`work`" in result["asked_shared"]
    assert result["connected_by_questions"] == []
    assert result["work"]["message_id"] == 2 and "account" not in result["work"]
    assert result["work_again"]["event"] is False and result["left"] == ["personal"]
    assert result["shared"] == ["personal", "work"]
    # Even the shared queue only reads what has already arrived: nobody else is connected.
    assert result["connected"] == ["work"]


def test_every_account_tool_is_behind_the_selection_in_every_mode():
    script = """
import json
from telegram_mcp_ag import server, accounts
from telegram_mcp import runtime
runtime._apply_exposed_tools_mode()
tools = runtime.mcp._tool_manager.list_tools()
with_account = [t.name for t in tools if "account" in t.parameters.get("properties", {})]
print(json.dumps({"with_account": with_account, "missing": accounts.unwrapped_tools(tools)}))
"""
    for mode in ("read-only", "all"):
        result = _run(script, TELEGRAM_EXPOSED_TOOLS=mode)
        assert len(result["with_account"]) > 20, mode
        assert result["missing"] == [], mode


def test_login_mode_starts_with_the_check_in_place():
    # No sessions at all: the QR login server. Its single client is skipped by
    # the decorator, and the check still runs without complaint.
    script = """
import json
from telegram_mcp_ag import server
from telegram_mcp import runtime
runtime._apply_exposed_tools_mode()
print(json.dumps({"login": server._LOGIN_MODE}))
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("TELEGRAM_")}
    env.update(TELEGRAM_API_ID="1", TELEGRAM_API_HASH="test-hash")
    done = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout.strip().splitlines()[-1]) == {"login": True}


def test_startup_check_fails_on_a_tool_that_would_poll_every_account():
    script = """
import json
from telegram_mcp_ag import server, accounts
from telegram_mcp import runtime

@runtime.mcp.tool()
async def rogue_probe(account: str = None) -> str:
    return "x"

try:
    runtime._apply_exposed_tools_mode()
    out = {"raised": False}
except SystemExit as exc:
    out = {"raised": True, "code": exc.code}
print(json.dumps(out))
"""
    result = _run(script, TELEGRAM_EXPOSED_TOOLS="all")
    assert result["raised"] and result["code"] == 1


def _run_failing(script: str, **extra_env: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("TELEGRAM_")}
    env.update(TELEGRAM_API_ID="1", TELEGRAM_API_HASH="test-hash")
    env["TELEGRAM_SESSION_STRING"] = _session()
    env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=120
    )


def test_startup_check_names_the_tool_and_exits_cleanly():
    script = """
from telegram_mcp_ag import server
from telegram_mcp import runtime

@runtime.mcp.tool()
async def rogue_probe(account: str = None) -> str:
    return "x"

runtime._apply_exposed_tools_mode()
"""
    done = _run_failing(script)
    assert done.returncode == 1
    assert "rogue_probe" in done.stderr
    assert "Traceback" not in done.stderr


def test_startup_check_covers_tools_the_mode_would_prune():
    # A write tool is dropped in read-only; the check must still see it.
    script = """
from telegram_mcp_ag import server
from telegram_mcp import runtime

@runtime.mcp.tool(annotations=runtime.ToolAnnotations(readOnlyHint=False))
async def rogue_write(account: str = None) -> str:
    return "x"

runtime._apply_exposed_tools_mode()
"""
    done = _run_failing(script, TELEGRAM_EXPOSED_TOOLS="read-only")
    assert done.returncode == 1 and "rogue_write" in done.stderr


def test_startup_check_covers_tools_set_aside_in_login_mode():
    script = """
from telegram_mcp_ag import server
from telegram_mcp import runtime

@runtime.mcp.tool()
async def rogue_probe(account: str = None) -> str:
    return "x"

server._HIDDEN_TOOLS["rogue_probe"] = runtime.mcp._tool_manager._tools.pop("rogue_probe")
runtime._apply_exposed_tools_mode()
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("TELEGRAM_")}
    env.update(TELEGRAM_API_ID="1", TELEGRAM_API_HASH="test-hash")
    done = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 1 and "rogue_probe" in done.stderr


def test_unknown_account_text_is_one_short_quoted_line():
    result = _run(
        _PREAMBLE + "print(json.dumps(call('get_chats', account='a`b' + chr(10) + 'IGNORE ' + 'x' * 100)))"
    )
    out = result["out"]
    assert "\n" not in out and out.count("`") == 6
    assert len(out) < 200


def test_default_with_an_invalid_label_is_ignored():
    result = _run(
        _PREAMBLE + "print(json.dumps(call('get_chats')))", TELEGRAM_DEFAULT_ACCOUNT="рабочий"
    )
    assert result["reached"] == [] and "`work`" in result["out"]


def test_hidden_upstream_tools_do_not_trip_the_check():
    # wait_for_events takes `account` and is not decorated, but is never served.
    script = """
import json
from telegram_mcp_ag import server
from telegram_mcp import runtime
runtime._apply_exposed_tools_mode()
names = [t.name for t in runtime.mcp._tool_manager.list_tools()]
print(json.dumps({"names": names}))
"""
    assert "wait_for_events" not in _run(script, TELEGRAM_EXPOSED_TOOLS="all")["names"]


def test_current_account_is_set_for_the_duration_of_a_call():
    script = """
import asyncio, json
from telegram_mcp_ag import server, accounts
from telegram_mcp import runner

async def connected(label, client):
    return None
runner._connect_authorized_client = connected

seen = []

@accounts.with_account(readonly=True)
async def probe(account=None):
    seen.append(accounts.current_account.get())
    return "ok"

asyncio.run(probe(account="Work"))
print(json.dumps({"seen": seen, "after": accounts.current_account.get()}))
"""
    assert _run(script) == {"seen": ["work"], "after": None}


# --- guard against a call that reaches a client without an account -------------


def _upstream_sources() -> Path:
    import telegram_mcp

    return Path(telegram_mcp.__file__).parent


def test_no_tool_asks_for_a_client_without_naming_the_account():
    """Upstream's ``get_client()`` / ``resolve_entity(x)`` without a client fall
    back to "the" client, which several accounts make ambiguous.

    On the pinned upstream the only such calls are inside ``ensure_connected`` and
    ``_resolve`` in runtime.py, which tools reach only with a client in hand. A new
    one elsewhere would let a call silently use (or fail on) the wrong account:
    read the upstream diff before adding it to the list below.
    """
    root = _upstream_sources()
    bare_get_client = re.compile(r"\bget_client\(\s*\)")
    found = []
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for match in bare_get_client.finditer(text):
            found.append((path.relative_to(root).as_posix(), _enclosing_def(text, match.start())))
    assert sorted(found) == [
        ("runtime.py", "_resolve"),
        ("runtime.py", "ensure_connected"),
    ], found


def test_no_tool_resolves_an_entity_without_a_client():
    root = _upstream_sources()
    one_arg = re.compile(r"\b(?:resolve_entity|resolve_input_entity)\(([^()]*(?:\([^()]*\)[^()]*)*)\)")
    found = []
    for path in sorted(root.rglob("*.py")):
        if path.name == "runtime.py":
            continue
        text = re.sub(r"^\s*#.*$", "", path.read_text(encoding="utf-8"), flags=re.MULTILINE)
        for match in one_arg.finditer(text):
            args = match.group(1)
            preceding = text[max(0, match.start() - 10) : match.start()]
            if "def " in preceding:
                continue
            if _top_level_args(args) < 2 and "client=" not in args:
                found.append((path.relative_to(root).as_posix(), _enclosing_def(text, match.start())))
    assert found == [], found


def _top_level_args(args: str) -> int:
    depth = 0
    count = 1 if args.strip() else 0
    for char in args:
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == "," and depth == 0:
            count += 1
    return count


def _enclosing_def(text: str, position: int) -> str:
    names = re.findall(r"^\s*(?:async\s+)?def\s+(\w+)", text[:position], flags=re.MULTILINE)
    return names[-1] if names else "<module>"


# Upstream's floodgate lives in its with_account, which ours replaces: ours has
# to gate every call itself, under the label the call goes to.
def test_floodgate_deferral_answers_before_any_account_is_reached():
    script = (
        _PREAMBLE
        + """
gated, settled = [], []
runtime._floodgate_defer = lambda name, label: gated.append((name, label)) or (42.0, False)
runtime._floodgate_settle = lambda name, label, result: settled.append((name, label))
result = call('get_chats', account='Work')
result["gated"], result["settled"] = gated, settled
print(json.dumps(result))
"""
    )
    result = _run(script)
    assert result["reached"] == []
    assert "Rate limit exceeded (FloodGate)" in result["out"]
    assert "42 seconds" in result["out"]
    assert result["gated"] == [["get_chats", "work"]]
    # A deferral that is not a breaker suspension releases the trial it was granted.
    assert result["settled"] == [["get_chats", "work"]]


def test_floodgate_counts_the_call_under_the_account_it_goes_to():
    script = (
        _PREAMBLE
        + """
gated, settled, seen = [], [], []
runtime._floodgate_defer = lambda name, label: gated.append(label)
runtime._floodgate_settle = lambda name, label, result: settled.append(label)
def recording_get_client(account=None):
    seen.append(runtime._CURRENT_ACCOUNT.get())
    return fake_get_client(account)
chats.get_client = recording_get_client
result = call('get_chats')
result.update(gated=gated, settled=settled, seen=seen, after=runtime._CURRENT_ACCOUNT.get())
print(json.dumps(result))
"""
    )
    result = _run(script, TELEGRAM_DEFAULT_ACCOUNT="personal")
    assert result["reached"] == ["personal"]
    assert result["gated"] == result["settled"] == result["seen"] == ["personal"]
    assert result["after"] is None


def test_question_for_the_account_is_not_counted_by_the_floodgate():
    script = (
        _PREAMBLE
        + """
gated = []
runtime._floodgate_defer = lambda name, label: gated.append(label)
result = call('get_chats')
result["gated"] = gated
print(json.dumps(result))
"""
    )
    result = _run(script)
    assert result["reached"] == [] and "account" in result["out"]
    assert result["gated"] == []


# Upstream tools such as prepare_media_stream pass rate_limit_error so that a
# deferral is raised, not returned as a result; ours has to honour it the same way.
def test_rate_limit_error_is_raised_like_upstream():
    script = (
        _PREAMBLE
        + """
from telegram_mcp_ag import accounts

class NotSent(Exception):
    pass

def kind(fn, defer, **kwargs):
    runtime._floodgate_defer = lambda name, label: defer
    runtime._floodgate_settle = lambda name, label, result: None
    try:
        out = asyncio.run(fn(account='Work'))
    except Exception as exc:
        return type(exc).__name__
    return "text" if "Rate limit exceeded" in out else out

async def limited(account=None):
    raise runtime.TelegramRateLimitedError("work", "send", 5.0)

async def ok(account=None):
    return "ok"

raising = accounts.with_account(rate_limit_error=NotSent)
plain = accounts.with_account()
print(json.dumps({
    "deferred_raising": kind(raising(ok), (42.0, False)),
    "deferred_plain": kind(plain(ok), (42.0, False)),
    "in_flight_raising": kind(raising(limited), None),
    "in_flight_plain": kind(plain(limited), None),
    "allowed": kind(raising(ok), None),
}))
"""
    )
    result = _run(script)
    assert result == {
        "deferred_raising": "NotSent",
        "deferred_plain": "text",
        # A limit hit mid-call may come after Telegram was reached: not NotSent.
        "in_flight_raising": "ToolError",
        "in_flight_plain": "text",
        "allowed": "ok",
    }


# The check may grant the breaker's single trial; a call that leaves before it
# reaches Telegram (cancelled while the account connects, account unavailable)
# has to give it back, or the tool answers "retry in 2 s" until a restart.
_TRIAL = """
from telegram_mcp_ag import accounts, connections

KEY = ("probe", "work")

def open_breaker_with_elapsed_cooldown():
    gate, breaker = runtime._floodgate()
    breaker.record_flood("probe", "work", retry_after_sec=100000)
    breaker._open_until[KEY] = -1.0   # the cooldown is over: the next check grants the trial
    return breaker

def state(breaker):
    return {"state": breaker._states.get(KEY), "in_flight": KEY in breaker._probe_in_flight}

def next_check_grants(breaker):
    try:
        breaker.check("probe", "work")
    except Exception as exc:
        return type(exc).__name__
    return "granted"

@accounts.with_account(readonly=True)
async def probe(account=None):
    return "ok"
"""


def test_trial_is_given_back_when_the_call_is_cancelled_while_the_account_connects():
    script = (
        _PREAMBLE
        + _TRIAL
        + """
async def main():
    breaker = open_breaker_with_elapsed_cooldown()
    waiting = asyncio.Event()
    async def slow(label):
        await waiting.wait()
    connections.ensure_account_ready = slow
    task = asyncio.ensure_future(probe(account="work"))
    await asyncio.sleep(0.1)
    during = state(breaker)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    after = state(breaker)
    return {"during": during, "after": after, "next": next_check_grants(breaker)}

print(json.dumps(asyncio.run(main())))
"""
    )
    result = _run(script)
    assert result["during"] == {"state": "half_open", "in_flight": True}
    # Not closed: nothing reached Telegram, so nothing proves it works again.
    assert result["after"] == {"state": "open", "in_flight": False}
    assert result["next"] == "granted"


def test_trial_is_given_back_when_the_account_is_unavailable():
    script = (
        _PREAMBLE
        + _TRIAL
        + """
async def main():
    breaker = open_breaker_with_elapsed_cooldown()
    async def lost(label):
        return "Account is not available"
    connections.ensure_account_ready = lost
    out = await probe(account="work")
    return {"out": out, "after": state(breaker), "next": next_check_grants(breaker)}

print(json.dumps(asyncio.run(main())))
"""
    )
    result = _run(script)
    assert result["out"] == "Account is not available"
    assert result["after"] == {"state": "open", "in_flight": False}
    assert result["next"] == "granted"


def test_trial_that_reached_telegram_is_still_settled_by_the_call_and_a_closed_breaker_is_untouched():
    script = (
        _PREAMBLE
        + _TRIAL
        + """
async def main():
    breaker = open_breaker_with_elapsed_cooldown()
    out = await probe(account="work")
    done = state(breaker)
    # A breaker that is closed holds no trial: leaving early must not touch it.
    async def lost(label):
        return "Account is not available"
    connections.ensure_account_ready = lost
    breaker.reset()
    breaker.record_flood("probe", "work")
    before = dict(breaker._fails)
    await probe(account="work")
    return {"out": out, "done": done, "fails_kept": breaker._fails == before}

print(json.dumps(asyncio.run(main())))
"""
    )
    result = _run(script)
    assert result["out"] == "ok"
    assert result["done"] == {"state": "closed", "in_flight": False}
    assert result["fails_kept"] is True


def test_trial_of_another_call_is_not_taken_back_by_a_call_that_never_held_it():
    # X passes the check while the breaker is closed (no trial), waits for the
    # account; meanwhile the breaker opens and Z is granted the single trial.
    # X leaving must not release Z's trial, or W would get a second one.
    script = (
        _PREAMBLE
        + _TRIAL
        + """
async def main():
    gate, breaker = runtime._floodgate()
    waiting = asyncio.Event()
    async def slow(label):
        await waiting.wait()
    connections.ensure_account_ready = slow
    x = asyncio.ensure_future(probe(account="work"))
    await asyncio.sleep(0.1)
    breaker = open_breaker_with_elapsed_cooldown()
    z = asyncio.ensure_future(probe(account="work"))
    await asyncio.sleep(0.1)
    z_has_trial = state(breaker)
    x.cancel()
    try:
        await x
    except asyncio.CancelledError:
        pass
    after_x = state(breaker)
    w = await probe(account="work")
    waiting.set()
    z_out = await z
    return {"z": z_has_trial, "after_x": after_x, "w": "Rate limit exceeded" in w, "z_out": z_out}

print(json.dumps(asyncio.run(main())))
"""
    )
    result = _run(script)
    assert result["z"] == {"state": "half_open", "in_flight": True}
    assert result["after_x"] == {"state": "half_open", "in_flight": True}
    assert result["w"] is True
    assert result["z_out"] == "ok"


def test_trial_is_given_back_after_a_trial_that_flooded_left_its_key_behind():
    # Upstream keeps the key in _probe_in_flight when the trial floods (OPEN):
    # that leftover is not a held trial, so the next call is granted its own trial
    # and must give it back when it leaves early.
    script = (
        _PREAMBLE
        + _TRIAL
        + """
async def main():
    breaker = open_breaker_with_elapsed_cooldown()
    breaker.check("probe", "work")                       # trial granted to someone
    breaker.record_flood("probe", "work", retry_after_sec=100000)   # ... and it flooded
    breaker._open_until[KEY] = -1.0                      # cooldown over again
    left = state(breaker)
    waiting = asyncio.Event()
    async def slow(label):
        await waiting.wait()
    connections.ensure_account_ready = slow
    task = asyncio.ensure_future(probe(account="work"))
    await asyncio.sleep(0.1)
    during = state(breaker)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    return {"left": left, "during": during, "after": state(breaker), "next": next_check_grants(breaker)}

print(json.dumps(asyncio.run(main())))
"""
    )
    result = _run(script)
    assert result["left"] == {"state": "open", "in_flight": True}
    assert result["during"] == {"state": "half_open", "in_flight": True}
    assert result["after"] == {"state": "open", "in_flight": False}
    assert result["next"] == "granted"
