"""transcribe_voice_messages: requests through upstream's sender, rounds, waiting, budget.

No network: a stand-in client answers the requests, the way Telegram would, and
pushes ``updateTranscribedAudio`` to the handlers the tool installed. The tool
function is called without its account wrapper (``inspect.unwrap``): what the
wrapper does is covered in test_account_selection.py.

The first group ("guards") pins what the tool takes from the pinned upstream.
When one of them fails after bumping the upstream SHA in pyproject.toml, read the
diff of telegram_mcp/transcription.py and telegram_mcp/runtime.py before changing
the test (plan/voice-transcription/02-decisions.md, R-2).
"""

import asyncio
import inspect
import json
import os
import time
from types import SimpleNamespace

import pytest
from telethon import events
from telethon.crypto import AuthKey
from telethon.errors import BadRequestError
from telethon.errors.common import AuthKeyNotFound, BadMessageError
from telethon.errors.rpcbaseerrors import ServerError, TimedOutError
from telethon.errors.rpcerrorlist import (
    AuthKeyUnregisteredError,
    FloodPremiumWaitError,
    FloodWaitError,
    PremiumAccountRequiredError,
    PremiumCurrentlyUnavailableError,
    PhoneCodeInvalidError,
    SessionPasswordNeededError,
    UserDeactivatedBanError,
    UserDeactivatedError,
)
from telethon.sessions import StringSession
from telethon.tl import functions, types


def _dummy_session_string() -> str:
    session = StringSession()
    session.set_dc(2, "149.154.167.51", 443)
    session.auth_key = AuthKey(data=os.urandom(256))
    return session.save()


os.environ.setdefault("TELEGRAM_API_ID", "1")
os.environ.setdefault("TELEGRAM_API_HASH", "test-hash")
os.environ.setdefault("TELEGRAM_SESSION_STRING", _dummy_session_string())

from telegram_mcp import runtime  # noqa: E402
from telegram_mcp import transcription as upstream_transcription  # noqa: E402
from telegram_mcp.account_labels import canonical_account_label  # noqa: E402

from telegram_mcp_ag import server  # noqa: E402

LABEL = "TESTACC"


# ---------------------------------------------------------------------------
# A client that stands in for Telegram
# ---------------------------------------------------------------------------


def ready(text, *, tid=1, **extra):
    return SimpleNamespace(
        text=text, pending=False, transcription_id=tid,
        trial_remains_num=extra.get("trial_remains_num"),
        trial_remains_until_date=extra.get("trial_remains_until_date"),
    )


def pending(tid, text=""):
    return SimpleNamespace(
        text=text, pending=True, transcription_id=tid,
        trial_remains_num=None, trial_remains_until_date=None,
    )


def make_message(message_id, duration=10):
    return SimpleNamespace(
        id=message_id,
        sender=SimpleNamespace(first_name="Anna", last_name=None, title=None, id=1),
        date=None,
        voice=SimpleNamespace(),
        video_note=None,
        audio=None,
        video=None,
        media=SimpleNamespace(),
        document=SimpleNamespace(attributes=[SimpleNamespace(duration=duration)]),
    )


class FakeClient:
    """``reply(client, msg_id, n)`` -> what Telegram answers to the n-th request for msg_id."""

    def __init__(self, reply, *, premium=True, message_ids=range(1, 40)):
        self.reply = reply
        self.premium = premium
        self.handlers = []
        self.sent = []  # message ids, one per real send
        self._flood_waited_requests = {}
        self._sender = SimpleNamespace(send=self._send)
        self._messages = {i: make_message(i) for i in message_ids}

    async def _call(self, sender, request, **kwargs):
        return await sender.send(request)

    async def _send(self, request, **kwargs):
        assert isinstance(request, functions.messages.TranscribeAudioRequest)
        msg_id = request.msg_id
        self.sent.append(msg_id)
        answer = self.reply(self, msg_id, self.sent.count(msg_id))
        if inspect.isawaitable(answer):
            answer = await answer
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def add_event_handler(self, callback, event):
        self.handlers.append((callback, event))

    def remove_event_handler(self, callback, event=None):
        self.handlers = [
            (cb, ev) for cb, ev in self.handlers
            if not (cb == callback and isinstance(ev, type(event)))
        ]

    async def push(self, tid, text, *, is_pending=False):
        update = SimpleNamespace(transcription_id=tid, text=text, pending=is_pending)
        for callback, event in list(self.handlers):
            if isinstance(event, events.Raw):
                await callback(update)

    def push_later(self, delay, tid, text, *, is_pending=False):
        async def later():
            await asyncio.sleep(delay)
            await self.push(tid, text, is_pending=is_pending)

        return asyncio.ensure_future(later())

    async def get_me(self):
        self.get_me_calls = getattr(self, "get_me_calls", 0) + 1
        return SimpleNamespace(premium=self.premium)

    async def get_input_entity(self, entity):
        return entity

    async def get_messages(self, entity, ids=None):
        self.get_messages_calls = getattr(self, "get_messages_calls", 0) + 1
        if isinstance(ids, list):
            if getattr(self, "skip_unknown_ids", False):
                # Telegram's way: an id it does not know is simply not in the answer.
                return [self._messages[i] for i in ids if i in self._messages]
            return [self._messages.get(i) for i in ids]
        return self._messages.get(ids)


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    server._ACCOUNT_STATE.clear()
    # The wait for a text that never comes is 30 s in life.
    monkeypatch.setattr(server, "TRANSCRIPT_UPDATE_WAIT_SECONDS", 0.05)
    yield
    server._ACCOUNT_STATE.clear()


def run_tool(monkeypatch, client, message_ids, *, label=LABEL, before=None, **kwargs):
    """Call the tool once; returns (answer dict, client)."""
    monkeypatch.setattr(server, "get_client", lambda account=None: client)

    async def connected(cl):
        return None

    async def entity(chat_id, cl):
        return "chat"

    monkeypatch.setattr(server, "ensure_connected", connected)
    monkeypatch.setattr(server, "resolve_entity", entity)
    core = inspect.unwrap(server.transcribe_voice_messages)

    async def main():
        token = runtime._CURRENT_ACCOUNT.set(label)
        try:
            if before is not None:
                before()
            raw = await core(chat_id=1, message_ids=list(message_ids), **kwargs)
            flood_seen = runtime._FLOOD_SEEN.get()
        finally:
            runtime._CURRENT_ACCOUNT.reset(token)
        return raw, flood_seen

    raw, flood_seen = asyncio.run(main())
    try:
        answer = json.loads(raw)
    except ValueError:  # an error text, not an answer
        answer = {"_raw": raw}
    answer["_flood_seen"] = flood_seen
    return answer


def stub_error_formatter(monkeypatch):
    """The call's own error handler would mark the (in life, real) session lost: record instead."""
    seen = []

    def formatter(name, error, **kwargs):
        seen.append(error)
        return "RELOGIN"

    monkeypatch.setattr(server, "log_and_format_error", formatter)
    return seen


def by_id(answer):
    return {m["message_id"]: m for m in answer["messages"]}


# ---------------------------------------------------------------------------
# Guards: what the tool relies on in upstream
# ---------------------------------------------------------------------------


def test_guard_sender_is_a_coroutine_taking_client_and_request():
    sender = upstream_transcription._send_transcribe_request
    assert inspect.iscoroutinefunction(sender)
    assert list(inspect.signature(sender).parameters) == ["cl", "request"]
    assert server._send_transcribe_request is sender


def test_guard_runtime_names_we_use_exist():
    for name in (
        "tool_time_left", "FLOOD_WAIT_ERRORS", "TRANSCRIBE_FLOODGATE_CATEGORY",
        "try_floodgate_budget_admission", "TelegramRateLimitedError", "_CURRENT_ACCOUNT",
        "_FLOOD_SEEN", "_TOOL_DEADLINE",
        # accounts.py reads these under `except Exception`: a rename would turn the breaker
        # trial hand-back into a silent no-op.
        "_get_floodgate_enabled", "_floodgate",
    ):
        assert hasattr(runtime, name), name
    assert runtime.TRANSCRIBE_FLOODGATE_CATEGORY == "transcribe"
    # FloodPremiumWaitError is no FloodWaitError: the set has to name it.
    assert FloodPremiumWaitError in runtime.FLOOD_WAIT_ERRORS
    assert not issubclass(FloodPremiumWaitError, FloodWaitError)
    assert runtime.tool_time_left() is None  # no deadline outside a tool call


def test_guard_runner_names_we_use_exist():
    from telegram_mcp import runner

    for name in ("_session_locks", "_NotAuthorized", "SessionLockError", "_connect_authorized_client"):
        assert hasattr(runner, name), name


def _fill_transcribe_slots(label):
    """Take every slot of the label's transcribe budget; returns the refusal (seconds)."""
    for _ in range(100):
        wait = runtime.try_floodgate_budget_admission(label, "transcribe")
        if wait:
            return wait
    raise AssertionError("the transcribe budget never ran out")


def _guard_request():
    return functions.messages.TranscribeAudioRequest(peer="chat", msg_id=5)


def test_guard_full_budget_is_refused_without_sending():
    client = FakeClient(lambda c, m, n: ready("x"))

    async def main():
        token = runtime._CURRENT_ACCOUNT.set(LABEL)
        try:
            _fill_transcribe_slots(LABEL)
            with pytest.raises(runtime.TelegramRateLimitedError) as caught:
                await upstream_transcription._send_transcribe_request(client, _guard_request())
            return caught.value.retry_after_sec
        finally:
            runtime._CURRENT_ACCOUNT.reset(token)

    assert asyncio.run(main()) > 0
    assert client.sent == []


def test_guard_flood_wait_is_raised_at_once_and_remembered():
    client = FakeClient(lambda c, m, n: FloodWaitError(None, 40))
    request = _guard_request()

    async def main():
        started = time.monotonic()
        with pytest.raises(FloodWaitError) as caught:
            await upstream_transcription._send_transcribe_request(client, request)
        return caught.value.seconds, time.monotonic() - started

    seconds, took = asyncio.run(main())
    assert seconds == 40 and took < 5  # not slept through
    assert request.CONSTRUCTOR_ID in client._flood_waited_requests
    assert client.sent == [5]


def test_guard_no_account_label_takes_no_slot():
    client = FakeClient(lambda c, m, n: ready("x"))

    async def main():
        _fill_transcribe_slots("OTHER")
        return await upstream_transcription._send_transcribe_request(client, _guard_request())

    assert asyncio.run(main()).text == "x"
    assert client.sent == [5]


# ---------------------------------------------------------------------------
# Plain runs
# ---------------------------------------------------------------------------


def test_everything_ready_at_once_is_one_request_per_message(monkeypatch):
    client = FakeClient(lambda c, m, n: ready(f"text {m}", tid=m))
    answer = run_tool(monkeypatch, client, [1, 2, 3])

    assert client.sent == [1, 2, 3]
    assert answer["complete"] is True
    assert answer["processed_message_ids"] == [1, 2, 3]
    assert answer["remaining_message_ids"] == []
    assert answer["next_call"] is None
    assert [m["text"] for m in answer["messages"]] == ["text 1", "text 2", "text 3"]
    assert all(m["pending"] is False for m in answer["messages"])
    assert "stopped_reason" not in answer and "user_message" not in answer
    assert client.handlers == []


def test_requests_for_a_long_batch_are_sent_in_rounds(monkeypatch):
    client = FakeClient(lambda c, m, n: ready("t", tid=m))
    # no account label, no floodgate slots: this test is about the rounds
    answer = run_tool(monkeypatch, client, list(range(1, 14)), label=None, max_chunk_messages=6)
    assert answer["chunk_count"] == 3
    assert client.sent == list(range(1, 14))
    assert answer["complete"] is True


def test_old_retry_arguments_are_accepted_and_not_passed_on(monkeypatch):
    client = FakeClient(lambda c, m, n: pending(m) if n == 1 else pending(m + 100))
    answer = run_tool(monkeypatch, client, [1], retry_count=4, retry_delay=2.0)
    assert answer["complete"] is False
    assert "retry_count" not in answer["next_call"]
    assert "retry_delay" not in answer["next_call"]
    assert answer["next_call"]["message_ids"] == [1]


# ---------------------------------------------------------------------------
# pending and the update that carries the final text
# ---------------------------------------------------------------------------


def test_text_pushed_before_the_reply_is_used(monkeypatch):
    async def reply(client, msg_id, n):
        await client.push(100, "final text")
        return pending(100, "part")

    client = FakeClient(reply)
    answer = run_tool(monkeypatch, client, [1])
    assert client.sent == [1]
    item = answer["messages"][0]
    assert item["text"] == "final text" and item["pending"] is False
    assert "partial_text" not in item
    assert answer["complete"] is True


def test_text_pushed_after_the_reply_is_used(monkeypatch):
    def reply(client, msg_id, n):
        client.push_later(0.01, 100, "final text")
        return pending(100, "part")

    client = FakeClient(reply)
    answer = run_tool(monkeypatch, client, [1])
    assert client.sent == [1]
    assert answer["messages"][0]["text"] == "final text"
    assert client.handlers == []


def test_text_pushed_while_the_repeated_request_is_in_flight_is_used(monkeypatch):
    async def reply(client, msg_id, n):
        if n == 1:
            return pending(100, "part")
        await client.push(100, "final text")
        return pending(101, "part")

    client = FakeClient(reply)
    answer = run_tool(monkeypatch, client, [1])
    assert client.sent == [1, 1]
    assert answer["messages"][0]["text"] == "final text"
    assert answer["complete"] is True


def test_text_for_the_second_request_id_is_used_too(monkeypatch):
    async def reply(client, msg_id, n):
        if n == 1:
            return pending(100, "part")
        await client.push(101, "final text")
        return pending(101, "part")

    client = FakeClient(reply)
    answer = run_tool(monkeypatch, client, [1])
    assert answer["messages"][0]["text"] == "final text"


def test_text_pushed_while_the_repeated_request_fails_is_used(monkeypatch):
    async def reply(client, msg_id, n):
        if n == 1:
            return pending(100, "part")
        await client.push(100, "final text")
        return FloodWaitError(None, 30)

    client = FakeClient(reply)
    answer = run_tool(monkeypatch, client, [1])
    assert answer["messages"][0]["text"] == "final text"
    assert answer["complete"] is True
    assert "stopped_reason" not in answer
    assert "retry_after" not in answer
    assert "user_message" not in answer


def test_pending_from_an_early_round_is_looked_at_again_before_the_answer(monkeypatch):
    # 12 ids in rounds of 6: message 1 stays pending through its wait and repeat, its
    # text comes during round 2.
    async def reply(client, msg_id, n):
        if msg_id == 1:
            return pending(100, "part")
        if msg_id == 7:
            await client.push(100, "final text")
        return ready("t", tid=msg_id)

    client = FakeClient(reply)
    answer = run_tool(monkeypatch, client, list(range(1, 13)), max_chunk_messages=6)
    items = by_id(answer)
    assert items[1]["text"] == "final text"
    assert items[1]["pending"] is False
    assert answer["complete"] is True
    assert answer["remaining_message_ids"] == []


def test_no_update_means_exactly_one_repeated_request(monkeypatch):
    client = FakeClient(lambda c, m, n: pending(100 + n, f"part {n}"))
    answer = run_tool(monkeypatch, client, [1])

    assert client.sent == [1, 1]
    item = answer["messages"][0]
    assert item["pending"] is True
    assert item["text"] == ""
    assert item["partial_text"] == "part 2"
    assert "Неполный" in item["note"]
    assert answer["complete"] is False
    assert answer["processed_message_ids"] == []
    assert answer["remaining_message_ids"] == [1]
    assert answer["next_call"]["message_ids"] == [1]
    assert answer["user_message"]


def test_the_repeated_request_can_bring_the_text(monkeypatch):
    client = FakeClient(lambda c, m, n: pending(100, "part") if n == 1 else ready("final text", tid=101))
    answer = run_tool(monkeypatch, client, [1])
    assert client.sent == [1, 1]
    assert answer["messages"][0]["text"] == "final text"
    assert answer["complete"] is True


def test_an_intermediate_update_is_not_taken_for_the_result(monkeypatch):
    async def reply(client, msg_id, n):
        if n == 1:
            await client.push(100, "growing prefix of the text", is_pending=True)
        return pending(100, "short")

    client = FakeClient(reply)
    answer = run_tool(monkeypatch, client, [1])
    item = answer["messages"][0]
    assert item["text"] == ""
    assert item["pending"] is True
    assert item["partial_text"] == "growing prefix of the text"
    assert answer["remaining_message_ids"] == [1]


def test_a_pending_text_in_the_reply_is_never_the_text(monkeypatch):
    # The reply of a long recording carries the first words with pending=True.
    client = FakeClient(lambda c, m, n: pending(100 + n, "the first 47 words"))
    answer = run_tool(monkeypatch, client, [1])
    assert answer["messages"][0]["text"] == ""
    assert answer["messages"][0]["partial_text"] == "the first 47 words"


def test_one_pending_does_not_hold_back_the_others(monkeypatch):
    def reply(c, m, n):
        if m == 2:
            return pending(200 + n, "part")
        return ready(f"text {m}", tid=m)

    client = FakeClient(reply)
    answer = run_tool(monkeypatch, client, [1, 2, 3])
    items = by_id(answer)
    assert items[1]["text"] == "text 1" and items[3]["text"] == "text 3"
    assert items[2]["pending"] is True
    assert answer["processed_message_ids"] == [1, 3]
    assert answer["remaining_message_ids"] == [2]


# ---------------------------------------------------------------------------
# FloodWait
# ---------------------------------------------------------------------------


def _flood_on_third(error):
    def reply(c, m, n):
        return error if m == 3 else ready(f"text {m}", tid=m)

    return FakeClient(reply)


@pytest.mark.parametrize("error_class", [FloodWaitError, FloodPremiumWaitError])
def test_flood_wait_on_the_third_of_six_keeps_the_first_two(monkeypatch, error_class):
    client = _flood_on_third(error_class(None, 40))
    answer = run_tool(monkeypatch, client, [1, 2, 3, 4, 5, 6])

    items = by_id(answer)
    assert items[1]["text"] == "text 1" and items[2]["text"] == "text 2"
    assert answer["processed_message_ids"] == [1, 2]
    assert answer["remaining_message_ids"] == [3, 4, 5, 6]
    assert answer["stopped_reason"] == "flood_wait"
    assert answer["retry_after"] == 40
    assert answer["complete"] is False
    assert answer["next_call"]["message_ids"] == [3, 4, 5, 6]
    assert "40" in answer["user_message"]
    # the flooded request was the last one sent
    assert client.sent == [1, 2, 3]
    # handed to the floodgate like any upstream tool does
    assert answer["_flood_seen"] is True
    assert client.handlers == []


def test_a_flood_cached_by_a_parallel_call_stops_without_a_request(monkeypatch):
    client = FakeClient(lambda c, m, n: ready("x"))
    request = functions.messages.TranscribeAudioRequest(peer="chat", msg_id=1)
    client._flood_waited_requests[request.CONSTRUCTOR_ID] = time.time() + 40
    answer = run_tool(monkeypatch, client, [1, 2])

    assert client.sent == []
    assert answer["stopped_reason"] == "flood_wait"
    assert 38 <= answer["retry_after"] <= 40
    assert answer["remaining_message_ids"] == [1, 2]
    assert answer["_flood_seen"] is True


def test_flood_wait_is_recorded_in_the_floodgate_state(monkeypatch):
    # A wait above the transient limit (60 s) opens the breaker for the tool at once.
    client = _flood_on_third(FloodWaitError(None, 300))
    answer = run_tool(monkeypatch, client, [1, 2, 3], before=runtime._floodgate)
    _, breaker = runtime._floodgate()
    assert answer["stopped_reason"] == "flood_wait"
    assert answer["retry_after"] == 300
    cooldown = breaker.cooldown_remaining("transcribe_voice_messages", canonical_account_label(LABEL))
    assert cooldown and cooldown > 0, "the breaker did not learn about the flood"


def test_flood_wait_still_waits_for_texts_already_on_the_way(monkeypatch):
    def reply(client, msg_id, n):
        if msg_id == 1:
            client.push_later(0.02, 100, "final text")
            return pending(100)
        return FloodWaitError(None, 30)

    client = FakeClient(reply)
    answer = run_tool(monkeypatch, client, [1, 2])
    assert by_id(answer)[1]["text"] == "final text"
    assert answer["remaining_message_ids"] == [2]
    assert client.sent == [1, 2]  # no repeated request after the flood


def test_flood_wait_on_the_repeated_request_keeps_the_pending(monkeypatch):
    client = FakeClient(lambda c, m, n: pending(100, "part") if n == 1 else FloodWaitError(None, 30))
    answer = run_tool(monkeypatch, client, [1])
    assert answer["stopped_reason"] == "flood_wait"
    assert answer["messages"][0]["pending"] is True
    assert answer["remaining_message_ids"] == [1]


# ---------------------------------------------------------------------------
# No floodgate slot
# ---------------------------------------------------------------------------


def test_no_slot_and_no_time_to_wait_returns_what_is_left(monkeypatch):
    client = FakeClient(lambda c, m, n: ready("x"))
    before = lambda: _fill_transcribe_slots(LABEL)  # noqa: E731
    answer = run_tool(monkeypatch, client, [1, 2], before=before, max_runtime_seconds=10, request_timeout=5)

    assert client.sent == []
    assert answer["stopped_reason"] == "rate_limit"
    assert answer["retry_after"] > 10
    assert answer["remaining_message_ids"] == [1, 2]
    assert answer["next_call"]["message_ids"] == [1, 2]
    assert answer["user_message"]
    # a local refusal is no flood: nothing is handed to the floodgate
    assert answer["_flood_seen"] is False


def test_no_slot_but_time_to_wait_waits_and_sends(monkeypatch):
    client = FakeClient(lambda c, m, n: ready(f"text {m}", tid=m))
    pauses = []

    async def pause(seconds):
        pauses.append(seconds)
        runtime._floodgate()[0].reset()  # the window moved on

    monkeypatch.setattr(server, "_pause", pause)
    before = lambda: _fill_transcribe_slots(LABEL)  # noqa: E731
    answer = run_tool(monkeypatch, client, [1, 2], before=before)

    assert len(pauses) == 1 and 0 < pauses[0] <= 40
    assert client.sent == [1, 2]
    assert answer["complete"] is True
    assert "stopped_reason" not in answer


def test_slots_taken_per_send_hold_a_batch_of_ten_to_nine_requests(monkeypatch):
    # The budget is 9 per 32 s: the tenth request has to wait, whatever the call does.
    client = FakeClient(lambda c, m, n: ready("x", tid=m))
    waits = []

    async def pause(seconds):
        waits.append(seconds)
        runtime._floodgate()[0].reset()

    monkeypatch.setattr(server, "_pause", pause)
    answer = run_tool(monkeypatch, client, list(range(1, 11)), max_chunk_messages=10)
    assert answer["complete"] is True
    assert len(waits) == 1
    assert client.sent == list(range(1, 11))


# ---------------------------------------------------------------------------
# Time budget
# ---------------------------------------------------------------------------


class _Clock:
    def __init__(self):
        self.now = 0.0


def test_deadline_of_the_tool_call_ends_the_call_with_the_rest_in_next_call(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(server, "_now", lambda: clock.now)

    def reply(client, msg_id, n):
        clock.now += 4  # every request takes 4 s
        return ready(f"text {msg_id}", tid=msg_id)

    client = FakeClient(reply)

    def before():
        # 17 s left for the call: 12 s after the 5 s margin
        runtime._TOOL_DEADLINE.set(asyncio.get_running_loop().time() + 17)

    answer = run_tool(monkeypatch, client, [1, 2, 3, 4, 5], before=before, request_timeout=5)

    assert client.sent == [1, 2]
    assert answer["stopped_reason"] == "time_budget"
    assert "retry_after" not in answer
    assert answer["remaining_message_ids"] == [3, 4, 5]
    assert answer["next_call"]["message_ids"] == [3, 4, 5]
    assert answer["complete"] is False
    assert client.handlers == []


def test_without_a_tool_deadline_only_max_runtime_seconds_counts(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(server, "_now", lambda: clock.now)

    def reply(client, msg_id, n):
        clock.now += 4
        return ready("x", tid=msg_id)

    client = FakeClient(reply)
    answer = run_tool(monkeypatch, client, [1, 2, 3, 4, 5, 6], max_runtime_seconds=10, request_timeout=5)
    # 10 s: after two 4-second requests there are 2 s left, under the 5 s patience
    assert client.sent == [1, 2]
    assert answer["stopped_reason"] == "time_budget"


def test_the_wait_for_texts_stops_at_the_end_of_the_budget(monkeypatch):
    loop_clock = {"skew": 0.0}

    def clock():
        return asyncio.get_running_loop().time() + loop_clock["skew"]

    monkeypatch.setattr(server, "_now", clock)
    monkeypatch.setattr(server, "TRANSCRIPT_UPDATE_WAIT_SECONDS", 30.0)

    def reply(client, msg_id, n):
        loop = asyncio.get_running_loop()
        loop.call_later(0.02, lambda: loop_clock.update(skew=20.0))  # time passes while waiting
        client.push_later(0.05, 999, "somebody else's", is_pending=True)  # wakes the wait up
        return pending(100 + msg_id, "part")

    client = FakeClient(reply)
    answer = run_tool(monkeypatch, client, [1], max_runtime_seconds=10, request_timeout=5)
    # the call ends 10 s after its start: no time left to ask again
    assert client.sent == [1]
    assert answer["stopped_reason"] == "time_budget"
    assert answer["messages"][0]["pending"] is True
    assert answer["remaining_message_ids"] == [1]


# ---------------------------------------------------------------------------
# Cancellation and the handler
# ---------------------------------------------------------------------------


def test_cancelled_call_takes_its_handler_off(monkeypatch):
    client = FakeClient(lambda c, m, n: pending(100, "part"))
    monkeypatch.setattr(server, "TRANSCRIPT_UPDATE_WAIT_SECONDS", 30.0)
    monkeypatch.setattr(server, "get_client", lambda account=None: client)

    async def connected(cl):
        return None

    async def entity(chat_id, cl):
        return "chat"

    monkeypatch.setattr(server, "ensure_connected", connected)
    monkeypatch.setattr(server, "resolve_entity", entity)
    core = inspect.unwrap(server.transcribe_voice_messages)

    async def main():
        task = asyncio.ensure_future(core(chat_id=1, message_ids=[1]))
        for _ in range(200):
            if client.sent and client.handlers:
                break
            await asyncio.sleep(0.01)
        assert len(client.handlers) == 1  # installed, waiting for the text
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert client.handlers == []


def test_the_handler_is_installed_before_the_first_request(monkeypatch):
    seen = []

    def reply(client, msg_id, n):
        seen.append(len(client.handlers))
        return ready("x")

    run_tool(monkeypatch, FakeClient(reply), [1])
    assert seen == [1]


def test_the_handler_is_taken_off_when_the_call_fails(monkeypatch):
    client = FakeClient(lambda c, m, n: AuthKeyUnregisteredError(None))
    stub_error_formatter(monkeypatch)
    run_tool(monkeypatch, client, [1])
    assert client.handlers == []


# ---------------------------------------------------------------------------
# Quota of a free account
# ---------------------------------------------------------------------------


def test_free_quota_ends_on_the_second_message(monkeypatch):
    def reply(client, msg_id, n):
        if msg_id == 2:
            return PremiumAccountRequiredError(None)
        return ready(f"text {msg_id}", tid=msg_id, trial_remains_num=2, trial_remains_until_date=1_900_000_000)

    client = FakeClient(reply, premium=False)
    _free(client)  # the limit is known and the recordings fit: so it is the quota
    answer = run_tool(monkeypatch, client, [1, 2, 3, 4])

    items = by_id(answer)
    assert items[1]["text"] == "text 1"
    for message_id in (2, 3, 4):
        assert "quota" in items[message_id]["error"]
    assert client.sent == [1, 2]
    assert server._account_state(client)["trial_remains_num"] == 0
    assert answer["complete"] is True


def test_known_remaining_quota_skips_the_excess_before_any_request(monkeypatch):
    client = FakeClient(lambda c, m, n: ready("x", tid=m), premium=False)
    server._account_state(client)["trial_remains_num"] = 1
    answer = run_tool(monkeypatch, client, [1, 2, 3])
    assert client.sent == [1]
    items = by_id(answer)
    assert items[1]["text"] == "x"
    assert "quota" in items[2]["error"] and "quota" in items[3]["error"]


def test_the_answer_of_each_request_updates_the_known_quota(monkeypatch):
    client = FakeClient(
        lambda c, m, n: ready("x", tid=m, trial_remains_num=3 - m, trial_remains_until_date=1_900_000_000),
        premium=False,
    )
    answer = run_tool(monkeypatch, client, [1, 2])
    assert server._account_state(client)["trial_remains_num"] == 1
    assert by_id(answer)[2]["trial_remains_num"] == 1


def test_a_pending_recording_is_not_cut_by_the_spent_quota_on_repeat(monkeypatch):
    # Quota 3, ids 1-4. 1 and 2 pending; 3 ready and takes the last attempt; 4 is
    # refused. The text of 2 does not come, so 2 is left. On the repeat the quota
    # reads 0, but the attempt for 2 is spent and Telegram has the text.
    def reply(client, msg_id, n):
        if msg_id == 4:
            return PremiumAccountRequiredError(None)
        if msg_id == 3:
            return ready("text 3", tid=3, trial_remains_num=0, trial_remains_until_date=1_900_000_000)
        if msg_id == 2 and n >= 3:
            return ready("text 2", tid=22)
        return pending(10 + msg_id, "part")

    async def reply_async(client, msg_id, n):
        if msg_id == 1 and n == 1:
            await client.push(11, "text 1")
        return reply(client, msg_id, n)

    client = FakeClient(reply_async, premium=False)
    first = run_tool(monkeypatch, client, [1, 2, 3, 4])
    assert first["remaining_message_ids"] == [2]
    assert server._account_state(client)["trial_remains_num"] == 0

    second = run_tool(monkeypatch, client, first["next_call"]["message_ids"])
    assert by_id(second)[2]["text"] == "text 2"
    assert second["complete"] is True
    assert client.sent.count(2) == 3


# ---------------------------------------------------------------------------
# Words
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "seconds, text",
    [(1, "около 1 секунду"), (2, "около 2 секунды"), (5, "около 5 секунд"), (21, "около 21 секунду"),
     (40, "около 40 секунд"), (90, "около 90 секунд"), (91, "около 2 минуты"), (300, "около 5 минут"),
     (3601, "около 61 минуту")],
)
def test_wait_phrase(seconds, text):
    assert server._wait_phrase(seconds) == text


@pytest.mark.parametrize("reason, wait", [("flood_wait", 40), ("rate_limit", 25), ("time_budget", None), (None, None)])
def test_incomplete_message_has_no_technical_words(reason, wait):
    message = server._incomplete_user_message(9, 0, 17, reason, wait)
    assert message.startswith("Расшифровано 9 из 26.")
    for word in ("FloodWait", "flood", "API", "квота запросов", "RPC"):
        assert word.lower() not in message.lower()


def test_every_transcription_request_goes_through_the_upstream_sender():
    source = inspect.getsource(server)
    # The request is built in one place and handed to _send_transcribe_request there;
    # a plain `cl(TranscribeAudioRequest(...))` anywhere would skip the floodgate slot.
    assert source.count("functions.messages.TranscribeAudioRequest(") == 1
    assert "_send_transcribe_request(self.cl, request)" in source


# ---------------------------------------------------------------------------
# Chat 3: Telegram's refusals on one recording, long recordings, long texts
# ---------------------------------------------------------------------------

FORBIDDEN_WORDS = ("floodwait", "flood", "api", "rpc", "квота запросов", "traceback")


def rpc_error(code):
    return BadRequestError(None, code, 400)


@pytest.mark.parametrize(
    "code, expected",
    [
        ("MSG_VOICE_TOO_LONG", "слишком длинная"),
        ("TRANSCRIPTION_FAILED", "не смог расшифровать"),
        ("MSG_VOICE_MISSING", "нет записи"),
    ],
)
def test_a_refusal_of_one_recording_is_an_item_and_the_rest_is_transcribed(monkeypatch, code, expected):
    def reply(client, msg_id, n):
        return rpc_error(code) if msg_id == 2 else ready(f"text {msg_id}", tid=msg_id)

    answer = run_tool(monkeypatch, FakeClient(reply), [1, 2, 3])
    items = by_id(answer)
    assert expected in items[2]["error"]
    assert items[1]["text"] == "text 1" and items[3]["text"] == "text 3"
    assert answer["complete"] is True and answer["processed_message_ids"] == [1, 2, 3]
    for word in FORBIDDEN_WORDS:
        assert word not in items[2]["error"].lower()


def test_the_advice_follows_whether_download_media_is_on(monkeypatch):
    def reply(client, msg_id, n):
        return rpc_error("MSG_VOICE_TOO_LONG")

    monkeypatch.setenv("TELEGRAM_EXPOSED_TOOLS", "read-only")
    off = by_id(run_tool(monkeypatch, FakeClient(reply), [1]))[1]["error"]
    assert "read-only+download_media" in off and "config.env" in off

    monkeypatch.setenv("TELEGRAM_EXPOSED_TOOLS", "read-only+download_media")
    on = by_id(run_tool(monkeypatch, FakeClient(reply), [1]))[1]["error"]
    assert "download_media" in on and "config.env" not in on


def test_any_other_refusal_names_only_the_code(monkeypatch):
    error = rpc_error("SOMETHING_NEW_42")
    answer = run_tool(monkeypatch, FakeClient(lambda c, m, n: error if m == 1 else ready("ok", tid=m)), [1, 2])
    text = by_id(answer)[1]["error"]
    assert "SOMETHING_NEW_42" in text
    assert "400" not in text and "caused by" not in text
    assert by_id(answer)[2]["text"] == "ok"


def test_a_premium_refusal_of_any_kind_is_the_quota(monkeypatch):
    error = BadRequestError(None, "PREMIUM_ACCOUNT_REQUIRED", 403)
    client = FakeClient(lambda c, m, n: error if m == 2 else ready("x", tid=m), premium=False)
    _free(client)
    answer = run_tool(monkeypatch, client, [1, 2, 3])
    assert "quota" in by_id(answer)[2]["error"] and "quota" in by_id(answer)[3]["error"]
    assert client.sent == [1, 2]


def test_a_refusal_on_the_repeated_request_is_that_recordings_error(monkeypatch):
    def reply(client, msg_id, n):
        if msg_id == 2:
            return ready("text 2", tid=2)
        if n == 1:
            return pending(11)
        return rpc_error("TRANSCRIPTION_FAILED")

    answer = run_tool(monkeypatch, FakeClient(reply), [1, 2])
    items = by_id(answer)
    assert "не смог расшифровать" in items[1]["error"]
    assert items[2]["text"] == "text 2"
    assert answer["complete"] is True


def test_a_broken_connection_on_the_repeated_request_leaves_it_pending(monkeypatch):
    def reply(client, msg_id, n):
        return pending(11) if n == 1 else ConnectionError("x")

    answer = run_tool(monkeypatch, FakeClient(reply), [1])
    assert by_id(answer)[1]["pending"] is True
    assert answer["remaining_message_ids"] == [1]
    assert answer["stopped_reason"] == "connection"


@pytest.mark.parametrize("on_repeat", [False, True])
def test_a_dead_session_is_not_swallowed(monkeypatch, on_repeat):
    seen = stub_error_formatter(monkeypatch)

    def reply(client, msg_id, n):
        if on_repeat:
            return pending(11) if n == 1 else AuthKeyUnregisteredError(None)
        return AuthKeyUnregisteredError(None) if msg_id == 2 else ready("x", tid=msg_id)

    client = FakeClient(reply)
    answer = run_tool(monkeypatch, client, [1] if on_repeat else [1, 2])
    assert answer["_raw"] == "RELOGIN"
    assert len(seen) == 1 and isinstance(seen[0], AuthKeyUnregisteredError)
    assert client.handlers == []


def _free(client, limit=300):
    state = server._account_state(client)
    state["weekly_quota"] = 3
    state["max_trial_duration_seconds"] = limit
    return state


def long_message(client, message_id, duration):
    client._messages[message_id] = make_message(message_id, duration=duration)


def test_a_recording_longer_than_the_free_limit_is_cut_before_the_request(monkeypatch):
    client = FakeClient(lambda c, m, n: ready("x", tid=m), premium=False)
    state = _free(client)
    long_message(client, 2, 400)
    answer = run_tool(monkeypatch, client, [1, 2, 3])
    items = by_id(answer)
    assert client.sent == [1, 3]
    assert "5 минут" in items[2]["error"] and "Premium" in items[2]["error"]
    assert items[1]["text"] == "x" and items[3]["text"] == "x"
    assert answer["complete"] is True
    assert state["trial_remains_num"] is None  # the quota was not touched


def test_a_long_recording_does_not_take_a_place_in_the_known_quota(monkeypatch):
    client = FakeClient(lambda c, m, n: ready("x", tid=m), premium=False)
    state = _free(client)
    state["trial_remains_num"] = 1
    long_message(client, 1, 999)
    answer = run_tool(monkeypatch, client, [1, 2])
    assert client.sent == [2]
    assert "5 минут" in by_id(answer)[1]["error"] and by_id(answer)[2]["text"] == "x"


def test_a_premium_account_sends_a_long_recording(monkeypatch):
    client = FakeClient(lambda c, m, n: ready("x", tid=m), premium=True)
    _free(client)
    long_message(client, 1, 900)
    answer = run_tool(monkeypatch, client, [1])
    assert client.sent == [1] and by_id(answer)[1]["text"] == "x"


def test_without_a_known_duration_nothing_is_cut(monkeypatch):
    client = FakeClient(lambda c, m, n: ready("x", tid=m), premium=False)
    _free(client)
    client._messages[1].document = SimpleNamespace(attributes=[])
    run_tool(monkeypatch, client, [1])
    assert client.sent == [1]


def test_without_a_known_limit_nothing_is_cut(monkeypatch):
    client = FakeClient(lambda c, m, n: ready("x", tid=m), premium=False)
    state = _free(client)
    state["max_trial_duration_seconds"] = None
    long_message(client, 1, 9999)

    async def no_limit(cl):
        return None, None

    monkeypatch.setattr(server, "_get_trial_limits", no_limit)
    run_tool(monkeypatch, client, [1])
    assert client.sent == [1]


def test_a_failed_read_of_the_limit_does_not_refuse_the_recording(monkeypatch):
    client = FakeClient(lambda c, m, n: ready("x", tid=m), premium=False)

    async def broken(cl):
        raise ConnectionError("down")

    monkeypatch.setattr(server, "_get_trial_limits", broken)
    run_tool(monkeypatch, client, [1])
    assert client.sent == [1]


def test_duration_phrase():
    assert server._duration_phrase(300) == "5 минут"
    assert server._duration_phrase(60) == "1 минута"
    assert server._duration_phrase(120) == "2 минуты"
    assert server._duration_phrase(100) == "100 секунд"
    assert server._duration_phrase(21) == "21 секунда"


def test_a_long_text_comes_whole_and_is_not_truncated(monkeypatch):
    text = "слово " * 5000
    answer = run_tool(monkeypatch, FakeClient(lambda c, m, n: ready(text, tid=m)), [1])
    item = by_id(answer)[1]
    assert item["text"] == text.strip() and item["truncated"] is False


def test_a_text_over_the_limit_is_cut_and_marked(monkeypatch):
    monkeypatch.setattr(server, "TRANSCRIPT_MAX_CHARS", 1000)
    text = "а" * 1500
    answer = run_tool(monkeypatch, FakeClient(lambda c, m, n: ready(text, tid=m)), [1])
    item = by_id(answer)[1]
    assert item["truncated"] is True
    assert item["text"] == "а" * 1000 + "... [truncated]"


def test_a_text_of_exactly_the_limit_is_not_truncated(monkeypatch):
    monkeypatch.setattr(server, "TRANSCRIPT_MAX_CHARS", 1000)
    answer = run_tool(monkeypatch, FakeClient(lambda c, m, n: ready("б" * 1000, tid=m)), [1])
    assert by_id(answer)[1]["truncated"] is False and len(by_id(answer)[1]["text"]) == 1000


def test_invisible_characters_are_still_removed(monkeypatch):
    answer = run_tool(monkeypatch, FakeClient(lambda c, m, n: ready("при\u200bвет", tid=m)), [1])
    assert by_id(answer)[1]["text"] == "привет"


def test_the_default_limit_is_a_hundred_thousand():
    assert server.TRANSCRIPT_MAX_CHARS == 100_000


def test_all_messages_are_read_with_one_request(monkeypatch):
    client = FakeClient(lambda c, m, n: ready("x", tid=m))
    answer = run_tool(monkeypatch, client, [1, 2, 3, 99])
    assert client.get_messages_calls == 1
    assert by_id(answer)[99]["error"] == "Message not found."


def test_the_texts_for_the_user_have_no_technical_words():
    texts = [
        server._recording_error_text(rpc_error(code))
        for code in ("MSG_VOICE_TOO_LONG", "TRANSCRIPTION_FAILED", "MSG_VOICE_MISSING", "X_Y")
    ] + [server._recording_error_text(TypeError("x"))]
    for text in texts:
        for word in FORBIDDEN_WORDS:
            assert word not in text.lower(), (word, text)


def run_access(monkeypatch, client):
    monkeypatch.setattr(server, "get_client", lambda account=None: client)

    async def connected(cl):
        return None

    monkeypatch.setattr(server, "ensure_connected", connected)
    return json.loads(asyncio.run(inspect.unwrap(server.check_transcription_access)()))


def test_the_access_note_for_premium_promises_no_unlimited_length(monkeypatch):
    client = FakeClient(lambda c, m, n: ready("x"), premium=True)
    _free(client)
    result = run_access(monkeypatch, client)
    assert result["is_premium"] is True
    assert "no weekly quota or duration limit" not in result["note"]
    assert "недельной квоты нет" in result["note"] and "не публикует" in result["note"]


def test_the_access_note_for_a_free_account_is_unchanged(monkeypatch):
    client = FakeClient(lambda c, m, n: ready("x"), premium=False)
    _free(client)
    result = run_access(monkeypatch, client)
    assert result["quota_known"] is False and "Remaining trial count" in result["note"]


# ---------------------------------------------------------------------------
# Chat 3, review: ids, error names, our bugs, connection, Premium, limits, words
# ---------------------------------------------------------------------------


def test_an_id_telegram_leaves_out_does_not_shift_the_others(monkeypatch):
    client = FakeClient(lambda c, m, n: ready(f"text {m}", tid=m))
    client.skip_unknown_ids = True
    answer = run_tool(monkeypatch, client, [1, 99, 3])
    items = by_id(answer)
    assert items[99]["error"] == "Message not found."
    assert items[1]["text"] == "text 1" and items[3]["text"] == "text 3"
    assert client.sent == [1, 3]


def test_an_id_repeated_in_the_input_is_asked_for_once(monkeypatch):
    client = FakeClient(lambda c, m, n: ready(f"text {m}", tid=m))
    client.skip_unknown_ids = True
    answer = run_tool(monkeypatch, client, [5, 5, 7])
    assert client.sent == [5, 7]
    assert [m["message_id"] for m in answer["messages"]] == [5, 7]
    assert by_id(answer)[7]["text"] == "text 7"


def test_the_error_name_comes_from_the_class_when_telethon_has_one():
    # For a known error `message` holds the kind (BAD_REQUEST), the name is in Telethon's table.
    error = PhoneCodeInvalidError(None)
    assert error.message == "BAD_REQUEST"
    assert server._telegram_error_code(error) == "PHONE_CODE_INVALID"
    assert server._telegram_error_code(rpc_error("SOMETHING_NEW_42")) == "SOMETHING_NEW_42"


def test_a_known_class_named_premium_account_required_is_the_quota(monkeypatch):
    class _Known(BadRequestError):
        pass

    monkeypatch.setitem(server._rpc_names(), _Known, "PREMIUM_ACCOUNT_REQUIRED")
    assert server._is_quota_error(_Known(None, "BAD_REQUEST", 400))


def test_only_the_exact_quota_name_is_the_quota():
    assert server._is_quota_error(PremiumAccountRequiredError(None))
    assert server._is_quota_error(rpc_error("PREMIUM_ACCOUNT_REQUIRED"))
    assert not server._is_quota_error(rpc_error("PREMIUM_REQUIRED_SOMETHING"))
    assert not server._is_quota_error(PremiumCurrentlyUnavailableError(None))


def test_premium_currently_unavailable_is_telegrams_trouble_not_an_empty_quota(monkeypatch):
    client = FakeClient(lambda c, m, n: PremiumCurrentlyUnavailableError(None), premium=False)
    _free(client)
    answer = run_tool(monkeypatch, client, [1, 2, 3])
    assert client.sent == [1]
    assert answer["stopped_reason"] == "connection"
    assert answer["remaining_message_ids"] == [1, 2, 3] and answer["processed_message_ids"] == []
    assert server._account_state(client)["trial_remains_num"] is None


def test_our_own_bug_on_one_recording_is_logged_and_keeps_the_rest(monkeypatch, capsys):
    def reply(client, msg_id, n):
        return TypeError("secret detail") if msg_id == 2 else ready(f"text {msg_id}", tid=msg_id)

    answer = run_tool(monkeypatch, FakeClient(reply), [1, 2, 3])
    items = by_id(answer)
    assert "TypeError" in items[2]["error"] and "secret detail" not in items[2]["error"]
    assert "связаться" not in items[2]["error"]
    assert items[1]["text"] == "text 1" and items[3]["text"] == "text 3"
    err = capsys.readouterr().err
    assert "Traceback" in err and "TypeError: secret detail" in err


def test_our_own_bug_on_the_repeated_request_is_logged_and_the_recording_stays_pending(monkeypatch, capsys):
    def reply(client, msg_id, n):
        return pending(11) if n == 1 else KeyError("x")

    answer = run_tool(monkeypatch, FakeClient(reply), [1])
    assert by_id(answer)[1]["pending"] is True and answer["remaining_message_ids"] == [1]
    assert "KeyError" in capsys.readouterr().err


def test_a_valueerror_that_is_not_telethons_is_a_bug(monkeypatch, capsys):
    answer = run_tool(monkeypatch, FakeClient(lambda c, m, n: ValueError("odd")), [1])
    assert "сбоя в самом сервере" in by_id(answer)[1]["error"]
    assert "ValueError: odd" in capsys.readouterr().err


CONNECTION_ERRORS = [
    pytest.param(lambda: ConnectionError("x"), id="connection"),
    pytest.param(lambda: OSError("x"), id="oserror"),
    pytest.param(lambda: ValueError("Request was unsuccessful 5 time(s)"), id="unsuccessful"),
    pytest.param(lambda: ServerError(None, "INTERNAL", 500), id="server-500"),
    pytest.param(lambda: TimedOutError(None, "Timeout", -503), id="timeout-503"),
    pytest.param(lambda: BadMessageError(None, 32), id="bad-message"),
    pytest.param(lambda: AuthKeyNotFound(), id="auth-key-not-found"),
    pytest.param(lambda: asyncio.TimeoutError(), id="timeout-error"),
]


@pytest.mark.parametrize("make_error", CONNECTION_ERRORS)
def test_a_broken_connection_on_the_first_request_leaves_everything_for_the_next_call(monkeypatch, make_error):
    client = FakeClient(lambda c, m, n: make_error())
    answer = run_tool(monkeypatch, client, [1, 2, 3])
    assert client.sent == [1]  # sending stops: the connection is down for all of them
    assert answer["complete"] is False and answer["stopped_reason"] == "connection"
    assert answer["remaining_message_ids"] == [1, 2, 3] and answer["processed_message_ids"] == []
    assert answer["next_call"]["message_ids"] == [1, 2, 3]
    assert "Связь с Telegram" in answer["user_message"]
    for word in FORBIDDEN_WORDS:
        assert word not in answer["user_message"].lower()


def test_a_broken_connection_in_the_middle_keeps_the_ready_ones(monkeypatch):
    def reply(client, msg_id, n):
        return ConnectionError("x") if msg_id == 2 else ready(f"text {msg_id}", tid=msg_id)

    answer = run_tool(monkeypatch, FakeClient(reply), [1, 2, 3])
    assert by_id(answer)[1]["text"] == "text 1"
    assert answer["remaining_message_ids"] == [2, 3] and answer["processed_message_ids"] == [1]
    assert "Расшифровано 1 из 3" in answer["user_message"]


def test_a_transient_telegram_error_on_the_repeated_request_is_not_final(monkeypatch):
    def reply(client, msg_id, n):
        return pending(11) if n == 1 else ServerError(None, "INTERNAL", 500)

    answer = run_tool(monkeypatch, FakeClient(reply), [1])
    assert by_id(answer)[1]["pending"] is True and "error" not in by_id(answer)[1]
    assert answer["stopped_reason"] == "connection"


@pytest.mark.parametrize("error", [UserDeactivatedError(None), UserDeactivatedBanError(None)])
def test_a_deleted_or_banned_account_is_a_session_error_not_a_recording_error(monkeypatch, error):
    seen = stub_error_formatter(monkeypatch)
    client = FakeClient(lambda c, m, n: error if m == 2 else ready("x", tid=m))
    answer = run_tool(monkeypatch, client, [1, 2])
    assert answer["_raw"] == "RELOGIN" and seen == [error]


def test_kinds_of_a_lost_session():
    kind = server._connections.session_error_kind
    connections = server._connections
    assert kind(UserDeactivatedError(None)) == connections.DEACTIVATED
    assert kind(UserDeactivatedBanError(None)) == connections.DEACTIVATED
    assert kind(AuthKeyUnregisteredError(None)) == connections.REVOKED
    assert kind(rpc_error("X")) is None
    # Telethon: the key may be forgotten temporarily or for good, and it cannot be told which (Р-24)
    assert kind(AuthKeyNotFound()) is None
    assert server._connections._connect_error_kind(AuthKeyNotFound()) == connections.TRANSIENT
    assert kind(BadMessageError(None, 32)) is None  # a connection trouble, not a lost session
    # any other 401 is a session Telegram no longer accepts; the 2FA prompt is not
    from telethon.errors.rpcbaseerrors import UnauthorizedError

    assert kind(UnauthorizedError(None, "UNAUTHORIZED", 401)) == connections.REVOKED
    assert kind(SessionPasswordNeededError(None)) is None


def test_the_text_for_a_deactivated_account_does_not_offer_a_new_login():
    text = server._connections.lost_text("work", server._connections.DEACTIVATED)
    assert "удалён или заблокирован" in text and "--relogin" not in text and "Relogin" not in text


def test_premium_bought_after_the_status_was_cached_is_noticed_before_a_refusal(monkeypatch):
    client = FakeClient(lambda c, m, n: ready("x", tid=m), premium=True)
    _free(client)
    server._account_state(client)["is_premium"] = False  # cached before the purchase
    long_message(client, 1, 900)
    long_message(client, 2, 900)
    answer = run_tool(monkeypatch, client, [1, 2])
    assert client.sent == [1, 2] and by_id(answer)[1]["text"] == "x"
    assert client.get_me_calls == 1


def test_a_still_free_account_is_refused_with_one_status_check(monkeypatch):
    client = FakeClient(lambda c, m, n: ready("x", tid=m), premium=False)
    _free(client)
    server._account_state(client)["is_premium"] = False
    long_message(client, 1, 900)
    long_message(client, 2, 900)
    answer = run_tool(monkeypatch, client, [1, 2])
    assert client.sent == [] and "5 минут" in by_id(answer)[1]["error"]
    assert client.get_me_calls == 1


def test_no_status_check_when_nothing_is_refused(monkeypatch):
    client = FakeClient(lambda c, m, n: ready("x", tid=m), premium=False)
    _free(client)
    server._account_state(client)["is_premium"] = False
    run_tool(monkeypatch, client, [1])
    assert getattr(client, "get_me_calls", 0) == 0


class ConfigClient(FakeClient):
    """Answers help.getAppConfig the way the test says, and records how it was asked."""

    def __init__(self, *args, config=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.config = config
        self.config_calls = []

    async def _call(self, sender, request, **kwargs):
        if isinstance(request, functions.help.GetAppConfigRequest):
            self.config_calls.append(kwargs)
            answer = self.config(self) if callable(self.config) else self.config
            if inspect.isawaitable(answer):
                answer = await answer
            if isinstance(answer, BaseException):
                raise answer
            return answer
        return await super()._call(sender, request, **kwargs)


def app_config(**values):
    return SimpleNamespace(
        config=SimpleNamespace(
            value=[
                SimpleNamespace(key=key, value=SimpleNamespace(value=value))
                for key, value in values.items()
            ]
        )
    )


FULL_CONFIG = app_config(transcribe_audio_trial_weekly_number=3, transcribe_audio_trial_duration_max=300)


def test_the_limits_are_read_without_sleeping_through_a_flood_wait(monkeypatch):
    client = ConfigClient(lambda c, m, n: ready("x", tid=m), premium=False, config=FULL_CONFIG)
    long_message(client, 1, 900)
    answer = run_tool(monkeypatch, client, [1])
    assert client.config_calls == [{"flood_sleep_threshold": 0}]
    assert "5 минут" in by_id(answer)[1]["error"]


def test_a_flood_wait_on_the_limits_means_unknown_and_is_not_repeated_until_it_is_over(monkeypatch):
    flood = FloodWaitError(None, capture=600)
    client = ConfigClient(lambda c, m, n: ready("x", tid=m), premium=False, config=flood)
    long_message(client, 1, 900)
    answer = run_tool(monkeypatch, client, [1])
    assert client.sent == [1] and by_id(answer)[1]["text"] == "x"  # not refused: the limit is unknown
    long_message(client, 2, 900)
    run_tool(monkeypatch, client, [2])
    assert len(client.config_calls) == 1


def test_a_flood_wait_on_the_limits_is_remembered_for_as_long_as_it_lasts(monkeypatch):
    client = ConfigClient(lambda c, m, n: ready("x", tid=m), premium=False,
                          config=FloodWaitError(None, capture=600))
    for message_id in (1, 2, 3):
        long_message(client, message_id, 900)
    now = {"t": 1000.0}
    monkeypatch.setattr(server, "_now", lambda: now["t"])
    run_tool(monkeypatch, client, [1])
    now["t"] += 300  # a short failure would be tried again by now; a 600 s flood not
    run_tool(monkeypatch, client, [2])
    assert len(client.config_calls) == 1
    now["t"] += 400
    run_tool(monkeypatch, client, [3])
    assert len(client.config_calls) == 2


def test_a_config_without_the_keys_is_not_asked_for_again(monkeypatch):
    client = ConfigClient(lambda c, m, n: ready("x", tid=m), premium=False, config=app_config())
    long_message(client, 1, 900)
    long_message(client, 2, 900)
    run_tool(monkeypatch, client, [1])
    run_tool(monkeypatch, client, [2])
    assert len(client.config_calls) == 1 and client.sent == [1, 2]


def test_a_read_of_the_limits_that_hangs_is_cut_off_and_does_not_refuse(monkeypatch):
    async def hang(cl):
        await asyncio.sleep(60)

    monkeypatch.setattr(server, "LIMITS_READ_SECONDS", 1.0)
    client = ConfigClient(lambda c, m, n: ready("x", tid=m), premium=False, config=hang)
    long_message(client, 1, 900)
    started = time.monotonic()
    answer = run_tool(monkeypatch, client, [1], max_runtime_seconds=20)
    assert time.monotonic() - started < 10
    assert client.sent == [1] and by_id(answer)[1]["text"] == "x"


def test_the_limits_read_is_skipped_when_the_call_has_no_time_left(monkeypatch):
    client = ConfigClient(lambda c, m, n: ready("x", tid=m), premium=False, config=FULL_CONFIG)
    long_message(client, 1, 900)
    assert asyncio.run(server._free_duration_limit(client, [{"duration": 900}], 1.5)) is None
    assert client.config_calls == []


def test_the_incomplete_message_names_refusals_apart_from_what_is_left(monkeypatch):
    client = FakeClient(
        lambda c, m, n: pending(m) if m == 6 else ready(f"text {m}", tid=m), premium=False
    )
    _free(client)
    long_message(client, 4, 900)
    long_message(client, 5, 900)
    answer = run_tool(monkeypatch, client, [1, 2, 3, 4, 5, 6])
    assert answer["remaining_message_ids"] == [6]
    message = answer["user_message"]
    assert message.startswith("Расшифровано 3 из 6.")
    assert "2 записи" in message and "повторять их не нужно" in message
    assert "1 запись" in message


def test_the_incomplete_message_counts_from_what_is_left():
    message = server._incomplete_user_message(3, 2, 1, "flood_wait", 40)
    assert message.startswith("Расшифровано 3 из 6.") and "осталась 1 запись" not in message
    assert "осталось 1 запись" in message and "около 40 секунд" in message
    assert "не нужно" not in server._incomplete_user_message(3, 0, 2, None, None)


# ---------------------------------------------------------------------------
# Review 2 of chat 3 (R-23)
# ---------------------------------------------------------------------------


class SleepingConfigClient(ConfigClient):
    """Telethon 1.45's rule: a flood that comes back is slept through when it is
    within the *client's* threshold (60), whatever ``_call`` was told."""

    flood_sleep_threshold = 60

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.slept = []

    async def _call(self, sender, request, **kwargs):
        if not isinstance(request, functions.help.GetAppConfigRequest):
            return await super()._call(sender, request, **kwargs)
        self.config_calls.append(kwargs)
        while True:
            try:
                return await sender.send(request)
            except FloodWaitError as error:
                if error.seconds > self.flood_sleep_threshold:
                    raise
                self.slept.append(error.seconds)
                self._flood_waited_requests[request.CONSTRUCTOR_ID] = time.time() + error.seconds
                self.config = FULL_CONFIG  # "after the sleep" it works

    async def _send(self, request, **kwargs):
        if isinstance(request, functions.help.GetAppConfigRequest):
            answer = self.config(self) if callable(self.config) else self.config
            if inspect.isawaitable(answer):
                answer = await answer
            if isinstance(answer, BaseException):
                raise answer
            return answer
        return await super()._send(request, **kwargs)


def test_a_real_flood_wait_on_the_limits_is_not_slept_through_and_sets_the_cache(monkeypatch):
    client = SleepingConfigClient(
        lambda c, m, n: ready("x", tid=m), premium=False, config=FloodWaitError(None, capture=30)
    )
    long_message(client, 1, 900)
    now = {"t": 1000.0}
    monkeypatch.setattr(server, "_now", lambda: now["t"])
    answer = run_tool(monkeypatch, client, [1])
    assert client.slept == []  # not slept through
    assert client.sent == [1] and by_id(answer)[1]["text"] == "x"
    assert server._account_state(client)["limits_retry_at"] == 1030.0  # the flood's own term
    assert client._flood_waited_requests[functions.help.GetAppConfigRequest.CONSTRUCTOR_ID] > time.time()


def test_the_limits_read_uses_the_clients_own_sender_at_every_send(monkeypatch):
    client = SleepingConfigClient(lambda c, m, n: ready("x", tid=m), premium=False, config=FULL_CONFIG)
    long_message(client, 1, 900)
    answer = run_tool(monkeypatch, client, [1])
    assert "5 минут" in by_id(answer)[1]["error"]


def test_a_request_that_got_no_answer_in_time_is_a_connection_stop_not_a_failed_recording(monkeypatch):
    async def hang(client, msg_id, n):
        await asyncio.sleep(60)

    client = FakeClient(hang)
    answer = run_tool(monkeypatch, client, [1, 2], request_timeout=5)
    assert answer["stopped_reason"] == "connection"
    assert answer["remaining_message_ids"] == [1, 2] and answer["processed_message_ids"] == []
    assert answer["next_call"]["message_ids"] == [1, 2]
    assert not any("error" in item for item in answer["messages"])


def test_a_timeout_on_the_repeated_request_leaves_it_pending_and_stops(monkeypatch):
    def reply(client, msg_id, n):
        return pending(11) if n == 1 else asyncio.TimeoutError()

    answer = run_tool(monkeypatch, FakeClient(reply), [1])
    assert by_id(answer)[1]["pending"] is True
    assert answer["stopped_reason"] == "connection" and answer["remaining_message_ids"] == [1]


def test_premium_required_for_a_recording_of_unknown_length_does_not_write_off_the_quota(monkeypatch):
    def reply(client, msg_id, n):
        return PremiumAccountRequiredError(None) if msg_id == 2 else ready(f"text {msg_id}", tid=msg_id)

    client = FakeClient(reply, premium=False)
    server._account_state(client)["limits_retry_at"] = 10**12  # the limit cannot be read
    answer = run_tool(monkeypatch, client, [1, 2, 3])
    items = by_id(answer)
    assert client.sent == [1, 2, 3]  # the rest went on
    assert items[1]["text"] == "text 1" and items[3]["text"] == "text 3"
    assert "длиннее бесплатного предела" in items[2]["error"] and "недельная квота" in items[2]["error"]
    assert "Premium" in items[2]["error"] and "download_media" in items[2]["error"]
    assert server._account_state(client)["trial_remains_num"] is None
    assert answer["complete"] is True


def test_premium_required_for_a_recording_of_unknown_duration_does_not_write_off_the_quota(monkeypatch):
    def reply(client, msg_id, n):
        return PremiumAccountRequiredError(None) if msg_id == 2 else ready(f"text {msg_id}", tid=msg_id)

    client = FakeClient(reply, premium=False)
    _free(client)
    client._messages[2] = SimpleNamespace(**{**vars(make_message(2)), "document": SimpleNamespace(attributes=[])})
    answer = run_tool(monkeypatch, client, [1, 2, 3])
    assert "длиннее бесплатного предела" in by_id(answer)[2]["error"]
    assert client.sent == [1, 2, 3] and server._account_state(client)["trial_remains_num"] is None


def test_premium_required_for_a_recording_with_zero_duration_is_unclear_not_the_quota(monkeypatch):
    # clients write duration=0 when they could not read it: that is "unknown", not "short"
    def reply(client, msg_id, n):
        return PremiumAccountRequiredError(None) if msg_id == 2 else ready(f"text {msg_id}", tid=msg_id)

    client = FakeClient(reply, premium=False)
    _free(client)
    long_message(client, 2, 0)
    answer = run_tool(monkeypatch, client, [1, 2, 3])
    assert "длиннее бесплатного предела" in by_id(answer)[2]["error"]
    assert by_id(answer)[3]["text"] == "text 3"
    assert client.sent == [1, 2, 3] and server._account_state(client)["trial_remains_num"] is None


def test_a_recording_with_zero_duration_is_not_cut_before_the_request(monkeypatch):
    client = FakeClient(lambda c, m, n: ready("x", tid=m), premium=False)
    _free(client, limit=0.5)
    long_message(client, 1, 0)
    answer = run_tool(monkeypatch, client, [1])
    assert client.sent == [1] and by_id(answer)[1]["text"] == "x"


def test_premium_required_under_the_known_limit_is_the_quota(monkeypatch):
    def reply(client, msg_id, n):
        return PremiumAccountRequiredError(None) if msg_id == 2 else ready(f"text {msg_id}", tid=msg_id)

    client = FakeClient(reply, premium=False)
    _free(client)
    long_message(client, 2, 300)  # exactly the limit: still under it
    answer = run_tool(monkeypatch, client, [1, 2, 3])
    assert "quota" in by_id(answer)[2]["error"] and "quota" in by_id(answer)[3]["error"]
    assert client.sent == [1, 2] and server._account_state(client)["trial_remains_num"] == 0


def test_a_premium_refusal_on_the_repeated_request_without_a_known_limit_is_that_recordings_error(monkeypatch):
    def reply(client, msg_id, n):
        if msg_id == 2:
            return ready("text 2", tid=2)
        return pending(11) if n == 1 else PremiumAccountRequiredError(None)

    client = FakeClient(reply, premium=False)
    server._account_state(client)["limits_retry_at"] = 10**12
    answer = run_tool(monkeypatch, client, [1, 2])
    assert "длиннее бесплатного предела" in by_id(answer)[1]["error"]
    assert by_id(answer)[2]["text"] == "text 2" and server._account_state(client)["trial_remains_num"] is None


@pytest.mark.parametrize(
    "config",
    [
        pytest.param(lambda c: ConnectionError("x"), id="connection"),
        pytest.param(lambda c: ServerError(None, "INTERNAL", 500), id="server"),
    ],
)
def test_a_failed_read_of_the_limits_is_not_remembered_beyond_the_call(monkeypatch, config):
    client = ConfigClient(lambda c, m, n: ready("x", tid=m), premium=False, config=config)
    long_message(client, 1, 900)
    long_message(client, 2, 900)
    run_tool(monkeypatch, client, [1])
    assert "limits_retry_at" not in server._account_state(client) or not server._account_state(client)["limits_retry_at"]
    client.config = FULL_CONFIG
    answer = run_tool(monkeypatch, client, [2])
    assert len(client.config_calls) == 2 and "5 минут" in by_id(answer)[2]["error"]


def test_a_timed_out_read_of_the_limits_is_not_remembered_beyond_the_call(monkeypatch):
    async def hang(cl):
        await asyncio.sleep(60)

    monkeypatch.setattr(server, "LIMITS_READ_SECONDS", 1.0)
    client = ConfigClient(lambda c, m, n: ready("x", tid=m), premium=False, config=hang)
    long_message(client, 1, 900)
    long_message(client, 2, 900)
    run_tool(monkeypatch, client, [1], max_runtime_seconds=20)
    client.config = FULL_CONFIG
    answer = run_tool(monkeypatch, client, [2], max_runtime_seconds=20)
    assert "5 минут" in by_id(answer)[2]["error"]
