"""Pins what the pinned upstream exposes through this package.

Each check runs in a fresh interpreter: importing ``telegram_mcp_ag.server``
registers tools on a process-wide MCP instance and prunes it, which would leak
into every other test module.

When this fails after bumping the upstream SHA in pyproject.toml, read the diff
before touching the expected set: a new name is a new capability the server
would hand to every user, and a tool that writes (to disk or to Telegram) behind
a ``readOnlyHint`` belongs in ``_HIDDEN_UPSTREAM_TOOLS``, not here.
"""

import json
import os
import subprocess
import sys

from telethon.crypto import AuthKey
from telethon.sessions import StringSession

_PROBE = """
import json, os
from telegram_mcp_ag import server
from telegram_mcp import runtime
runtime._apply_exposed_tools_mode()
tools = sorted(t.name for t in runtime.mcp._tool_manager.list_tools())
print(json.dumps({
    "tools": tools,
    "transcribe": os.environ.get("TELEGRAM_TRANSCRIBE"),
    "lock": os.environ.get("TELEGRAM_SESSION_LOCK"),
    "roots": os.environ.get("TELEGRAM_ALLOWED_ROOTS"),
}))
"""

# Upstream tools hidden by this package even though read-only mode lets them through.
EXPECTED_HIDDEN = {
    "transcribe_voice",
    "open_photo",
    "wait_for_events",
    "incoming_feed_status",
    "view_video",
    "prepare_upload",
    "prepare_media_stream",
    "preview_sticker",
    "get_media_download",
}

EXPECTED_READ_ONLY_TOOLS = {
    "check_transcription_access",
    "export_contacts",
    "get_admins",
    "get_banned_users",
    "get_blocked_users",
    "get_bot_info",
    "get_channel_stats",
    "get_chat",
    "get_chatlist_invite",
    "get_chats",
    "get_common_chats",
    "get_community_chats",
    "get_contact_chats",
    "get_contact_ids",
    "get_post_comments",
    "get_stories_feed",
    "get_custom_emoji_pack",
    "get_custom_emoji_packs",
    "get_direct_chat_by_contact",
    "get_drafts",
    "get_folder",
    "get_folder_limits",
    "get_folder_snapshot",
    "get_full_chat",
    "get_full_user",
    "get_gif_search",
    "get_history",
    "get_last_interaction",
    "get_me",
    "get_media_info",
    "get_member_admin_status",
    "get_message_context",
    "get_message_link",
    "get_message_reactions",
    "get_message_read_by",
    "get_message_stats",
    "get_messages",
    "get_messages_after",
    "get_messages_after_batch",
    "get_participants",
    "get_photo_sheet",
    "get_pinned_messages",
    "get_privacy_settings",
    "get_quick_replies",
    "get_read_status",
    "get_recent_actions",
    "get_scheduled_messages",
    "get_send_as",
    "get_sticker_pack",
    "get_sticker_sets",
    "get_sticker_sheet",
    "get_user_photos",
    "get_user_status",
    "inspect_document",
    "list_accounts",
    "list_calls",
    "list_chats",
    "list_communities",
    "list_contact_aliases",
    "list_contacts",
    "list_folders",
    "list_forum_topic_icons",
    "list_inline_buttons",
    "list_messages",
    "list_photos",
    "list_stories",
    "list_topics",
    "preview_custom_emoji",
    "resolve_phone",
    "resolve_username",
    "search_contacts",
    "search_global",
    "search_messages",
    "search_public_chats",
    "search_public_posts",
    "transcribe_voice_messages",
    "wait_for_chat_message",
    "wait_for_new_message",
    "wait_for_settled_message",
}


def _dummy_session_string() -> str:
    session = StringSession()
    session.set_dc(2, "149.154.167.51", 443)
    session.auth_key = AuthKey(data=os.urandom(256))
    return session.save()


def _probe(exposed_tools: str, **extra_env: str) -> dict:
    env = {
        **{k: v for k, v in os.environ.items() if k != "TELEGRAM_SESSION_LOCK"},
        "TELEGRAM_API_ID": "1",
        "TELEGRAM_API_HASH": "test-hash",
        "TELEGRAM_SESSION_STRING": _dummy_session_string(),
        "TELEGRAM_EXPOSED_TOOLS": exposed_tools,
        **extra_env,
    }
    done = subprocess.run(
        [sys.executable, "-c", _PROBE], env=env, capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_read_only_mode_exposes_exactly_the_reviewed_tools():
    assert set(_probe("read-only")["tools"]) == set(EXPECTED_READ_ONLY_TOOLS)


def test_download_media_is_added_by_the_download_mode():
    tools = set(_probe("read-only+download_media")["tools"])
    assert tools == set(EXPECTED_READ_ONLY_TOOLS) | {"download_media"}


def test_file_tools_are_added_only_by_name():
    tools = set(_probe("read-only+download_media,export_chat_history")["tools"])
    assert tools == set(EXPECTED_READ_ONLY_TOOLS) | {"download_media", "export_chat_history"}


def test_download_story_is_added_by_name_only():
    assert "download_story" not in set(_probe("read-only")["tools"])
    tools = set(_probe("read-only+download_story")["tools"])
    assert tools == set(EXPECTED_READ_ONLY_TOOLS) | {"download_story"}


def test_set_chat_username_is_not_a_read_only_tool():
    assert "set_chat_username" not in set(_probe("read-only")["tools"])


def test_server_imports_with_allowed_folders_and_registers_the_read_tools():
    # Only the import-time probe: it must not touch Telegram. That a real start
    # connects no client is checked in test_lazy_connect.py.
    probe = _probe("read-only", TELEGRAM_ALLOWED_FOLDERS="3")
    assert set(probe["tools"]) == set(EXPECTED_READ_ONLY_TOOLS)


def test_download_folder_is_set_up_only_when_a_file_tool_is_exposed(tmp_path):
    # A home of its own: loading the config writes the folder keys into it, and
    # a file shared with the next probe would carry them over.
    def probe(mode, name):
        home = tmp_path / name
        home.mkdir()
        return _probe(mode, HOME=str(home), USERPROFILE=str(home))

    assert probe("read-only", "a")["roots"] is None
    assert probe("all-download_media,export_chat_history,download_story", "b")["roots"] is None
    assert probe("read-only+download_media", "c")["roots"]
    assert probe("all", "d")["roots"]
    assert probe("read-only+export_chat_history", "e")["roots"]
    assert probe("none+download_media", "f")["roots"]
    assert probe("read-only+download_story", "g")["roots"]


def test_read_only_is_the_default_when_the_mode_is_missing_or_blank(tmp_path):
    # HOME points away from any real config.env, which could set the mode itself.
    home = {"HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    assert set(_probe("", **home)["tools"]) == set(EXPECTED_READ_ONLY_TOOLS)

    env = {k: v for k, v in os.environ.items() if k != "TELEGRAM_EXPOSED_TOOLS"}
    env.update(
        home,
        TELEGRAM_API_ID="1",
        TELEGRAM_API_HASH="test-hash",
        TELEGRAM_SESSION_STRING=_dummy_session_string(),
    )
    done = subprocess.run(
        [sys.executable, "-c", _PROBE], env=env, capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr
    tools = set(json.loads(done.stdout.strip().splitlines()[-1])["tools"])
    assert tools == set(EXPECTED_READ_ONLY_TOOLS)


def test_upstream_tools_we_replace_or_distrust_are_hidden_in_read_only():
    assert not EXPECTED_HIDDEN & set(_probe("read-only")["tools"])


def test_hidden_tools_stay_hidden_when_a_write_tool_is_opted_in():
    tools = set(_probe("read-only+send_message")["tools"])
    assert "send_message" in tools
    assert not EXPECTED_HIDDEN & tools


def test_hidden_tools_stay_hidden_in_all_mode():
    assert not EXPECTED_HIDDEN & set(_probe("all")["tools"])


def test_starting_a_media_download_by_hand_does_not_bring_back_its_status_tool():
    # Repeating start_media_download returns the status of the same job.
    tools = set(_probe("read-only+start_media_download")["tools"])
    assert tools == set(EXPECTED_READ_ONLY_TOOLS) | {"start_media_download"}


def test_write_tools_are_absent_in_read_only_mode():
    tools = set(_probe("read-only")["tools"])
    assert not {
        "send_message",
        "delete_message",
        "mark_as_read",
        "download_media",
        "export_chat_history",
        "edit_message_media",
        "report_spam",
    } & tools


def test_all_mode_exposes_report_spam():
    assert "report_spam" in set(_probe("all")["tools"])


def test_scheduled_message_edits_are_write_tools():
    all_tools = set(_probe("all")["tools"])
    read_only = set(_probe("read-only")["tools"])
    for name in ("edit_scheduled_message", "send_scheduled_messages_now"):
        assert name in all_tools
        assert name not in read_only


def test_upstream_transcription_cannot_be_turned_back_on():
    assert _probe("read-only", TELEGRAM_TRANSCRIBE="auto")["transcribe"] == "off"


# Desktop clients start several copies of the server on one session (Claude Desktop
# two at launch plus one for Cowork/Code, ChatGPT Desktop two in Work); upstream's
# default "exclusive" lock kills the extra ones.
def test_session_lock_defaults_to_shared():
    assert _probe("read-only")["lock"] == "shared"


def test_blank_session_lock_counts_as_unset():
    assert _probe("read-only", TELEGRAM_SESSION_LOCK="  ")["lock"] == "shared"


def test_session_lock_can_be_set_back_to_exclusive():
    assert _probe("read-only", TELEGRAM_SESSION_LOCK="exclusive")["lock"] == "exclusive"


_FOLDER_NAMES_PROBE = """
import inspect, json
from telegram_mcp import folder_allowlist as folders
upstream_refresh = folders.refresh
from telegram_mcp_ag import server, connections
names = ["_failed_reads", "_retries", "_refreshing", "_refresh_not_before", "_FOLDER_UPDATES",
         "refresh", "install", "is_configured", "allowed_chat_ids"]
print(json.dumps({
    "missing": [n for n in names if not hasattr(folders, n)],
    "types": [type(getattr(folders, n, None)).__name__ for n in names[:4]],
    "signatures": [list(inspect.signature(f).parameters) for f in (upstream_refresh, folders.install)],
    "wraps_upstream": connections._upstream_refresh is upstream_refresh,
    "installed": folders.refresh is connections._refresh_marking_interrupted,
}))
"""


def test_folder_allowlist_names_we_rely_on_exist_and_our_refresh_is_installed():
    # connections.py reads upstream's private state of folder reads and wraps `refresh`;
    # a new pin that renames any of this must fail here, not silently at a user's chats.
    # That upstream itself calls the wrapped `refresh` is checked by behaviour in
    # test_lazy_connect.py (reads cut off in its retry and in its update handler).
    env = {
        **os.environ,
        "TELEGRAM_API_ID": "1",
        "TELEGRAM_API_HASH": "test-hash",
        "TELEGRAM_SESSION_STRING": _dummy_session_string(),
    }
    done = subprocess.run(
        [sys.executable, "-c", _FOLDER_NAMES_PROBE],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout.strip().splitlines()[-1]) == {
        "missing": [],
        "types": ["dict", "dict", "dict", "dict"],
        "signatures": [["label", "client"], ["label", "client"]],
        "wraps_upstream": True,
        "installed": True,
    }


_BREAKER_PROBE = """
import json
from telegram_mcp.floodgate import flood_breaker as fb
b = fb.FloodCircuitBreaker()
print(json.dumps({
    "attrs": [n for n in ("_states", "_probe_in_flight", "_open_until") if not hasattr(b, n)],
    "consts": [n for n in ("_HALF_OPEN", "_OPEN") if not hasattr(fb, n)],
    "types": [type(b._states).__name__, type(b._probe_in_flight).__name__, type(b._open_until).__name__],
}))
"""


def test_flood_breaker_private_names_we_use_exist():
    # accounts.py gives a breaker trial back through these private names.
    done = subprocess.run(
        [sys.executable, "-c", _BREAKER_PROBE],
        env={**os.environ},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout.strip().splitlines()[-1]) == {
        "attrs": [],
        "consts": [],
        "types": ["dict", "set", "dict"],
    }
