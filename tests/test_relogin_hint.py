import os
from types import SimpleNamespace

import pytest
from telethon.crypto import AuthKey
from telethon.errors.rpcerrorlist import (
    AuthKeyDuplicatedError,
    AuthKeyInvalidError,
    AuthKeyUnregisteredError,
    ChannelPrivateError,
    SessionRevokedError,
)
from telethon.sessions import StringSession


def _dummy_session_string() -> str:
    session = StringSession()
    session.set_dc(2, "149.154.167.51", 443)
    session.auth_key = AuthKey(data=os.urandom(256))
    return session.save()


os.environ.setdefault("TELEGRAM_API_ID", "1")
os.environ.setdefault("TELEGRAM_API_HASH", "test-hash")
os.environ.setdefault("TELEGRAM_SESSION_STRING", _dummy_session_string())

from telegram_mcp_ag import relogin, server


@pytest.fixture(autouse=True)
def _redirect_config_path(monkeypatch, tmp_path):
    # _relogin_user_message() clears the session file as a side effect; without
    # this every test in this module would clear the real ~/telegram-mcp-ag/
    # config.env on whatever machine runs the suite.
    monkeypatch.setattr(server._config, "CONFIG_PATH", tmp_path / "config.env")


@pytest.fixture(autouse=True)
def _reset_account_state():
    # _relogin_user_message() records the account as lost in module-global state.
    from telegram_mcp_ag import connections

    yield
    connections._failures.clear()
    connections._ready.clear()


def _rpc_error(cls):
    # telethon RPC error constructors take the originating request; its
    # content is irrelevant to the error type itself.
    return cls(request=SimpleNamespace())


@pytest.mark.parametrize(
    "error_cls",
    [AuthKeyUnregisteredError, SessionRevokedError, AuthKeyInvalidError, AuthKeyDuplicatedError],
)
def test_relogin_user_message_covers_all_session_error_types(error_cls):
    server._config.write_values({"TELEGRAM_SESSION_STRING": "stale"}, server._config.CONFIG_PATH)
    message = server._relogin_user_message(_rpc_error(error_cls))
    assert message is not None
    assert "--relogin" in message or "-Relogin" in message
    # Leads with the terminal-free path: no client can restart the extension
    # for the user, so this must be the words a human reads and acts on.
    assert "QR" in message


def test_relogin_user_message_ignores_unrelated_errors():
    assert server._relogin_user_message(ValueError("something else")) is None


def test_relogin_user_message_clears_the_dead_session_on_disk():
    server._config.CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    server._config.write_values(
        {"TELEGRAM_API_ID": "1", "TELEGRAM_SESSION_STRING": "stale"},
        server._config.CONFIG_PATH,
    )

    server._relogin_user_message(_rpc_error(AuthKeyUnregisteredError))

    remaining = server._config.CONFIG_PATH.read_text(encoding="utf-8")
    assert "TELEGRAM_SESSION_STRING" not in remaining
    assert "TELEGRAM_API_ID" in remaining


@pytest.mark.parametrize(
    "system_name,expected_snippet",
    [
        ("Darwin", "--relogin"),
        ("Linux", "--relogin"),
        ("Windows", "-Relogin"),
    ],
)
def test_relogin_instructions_pick_the_right_command_for_a_known_os(monkeypatch, system_name, expected_snippet):
    monkeypatch.setattr(relogin.platform, "system", lambda: system_name)
    instructions = relogin.instructions()
    assert expected_snippet in instructions
    other_snippet = "-Relogin" if expected_snippet == "--relogin" else "--relogin"
    assert other_snippet not in instructions


def test_relogin_instructions_lists_both_commands_for_an_unknown_os(monkeypatch):
    monkeypatch.setattr(relogin.platform, "system", lambda: "FreeBSD")
    instructions = relogin.instructions()
    assert "--relogin" in instructions
    assert "-Relogin" in instructions


def test_log_and_format_error_fills_in_relogin_hint_for_session_errors():
    message = server.log_and_format_error("get_chats", _rpc_error(AuthKeyUnregisteredError))
    assert "--relogin" in message or "-Relogin" in message


def test_log_and_format_error_keeps_generic_message_for_other_errors():
    message = server.log_and_format_error("get_chats", ValueError("network down"))
    assert "--relogin" not in message and "-Relogin" not in message
    assert "error occurred" in message.lower()


def test_patch_reaches_every_wildcard_importing_tools_submodule():
    import importlib

    for name in (
        "accounts",
        "chats",
        "contacts",
        "custom_emoji",
        "events",
        "folders",
        "groups",
        "media",
        "messages",
        "profile",
    ):
        mod = importlib.import_module(f"telegram_mcp.tools.{name}")
        assert mod.log_and_format_error is server.log_and_format_error


# ---------------------------------------------------------------------------
# The command names the account
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("system", "expected"),
    [("Darwin", "--relogin --account work"), ("Linux", "--relogin --account work"), ("Windows", "-Relogin -Account work")],
)
def test_instructions_name_the_account(monkeypatch, system, expected):
    monkeypatch.setattr(relogin.platform, "system", lambda: system)

    assert expected in relogin.instructions("work")
    assert "--account" not in relogin.instructions() and "-Account" not in relogin.instructions()


def test_instructions_for_an_unknown_os_name_the_account_in_both_commands(monkeypatch):
    monkeypatch.setattr(relogin.platform, "system", lambda: "Plan9")

    text = relogin.instructions("Work")

    assert "--relogin --account work" in text and "-Relogin -Account work" in text


@pytest.mark.parametrize("label", ["w; rm -rf ~", "a b", "$(x)", "рабочий", ""])
def test_instructions_refuse_an_unsafe_label(label):
    from telegram_mcp_ag import config

    with pytest.raises(config.ConfigError):
        relogin.instructions(label)


def _logged_failures(monkeypatch):
    lines = []
    monkeypatch.setattr(
        server._runtime.logger, "error", lambda msg, *args, **kw: lines.append(msg % args)
    )
    return lines


def test_failure_reason_is_logged_without_the_exception_text(monkeypatch):
    lines = _logged_failures(monkeypatch)
    try:
        raise ValueError("no entity for +79990000000")
    except ValueError as error:
        server.log_and_format_error("get_chat", error, chat_id=123456789)

    line = next(text for text in lines if text.startswith("Tool failed:"))
    assert "tool=get_chat" in line
    assert "error=ValueError" in line
    assert "at=test_relogin_hint.py:" in line
    assert "79990000000" not in "".join(lines)
    assert "123456789" not in "".join(lines)


def test_logged_failure_names_telegrams_refusal(monkeypatch):
    lines = _logged_failures(monkeypatch)
    server.log_and_format_error("get_history", _rpc_error(ChannelPrivateError))

    assert any("error=ChannelPrivateError telegram=CHANNEL_PRIVATE" in text for text in lines)


def test_broken_error_log_does_not_cost_the_answer(monkeypatch):
    def broken(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(server, "_failure_summary", broken)

    assert "code:" in server.log_and_format_error("get_chats", ValueError("x"))
