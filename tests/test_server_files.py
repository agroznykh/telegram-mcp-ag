"""Server mode (HTTP): wide folders, upload quota, the two-hour cleanup, events and tool set.

The logic of ``server_files`` runs in-process on temp folders with fake times
(mtimes set by ``os.utime``, no sleeping). The wiring into the server runs in a
fresh interpreter like the other server-mode tests; nothing touches the network.
"""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from telegram_mcp_ag import serve_mode, server_files

sys.path.insert(0, os.path.dirname(__file__))
from test_server_mode import _HTTP, GOOD_KEY, _all_output, _env, _listed, _run, _start  # noqa: E402

NOW = 1_800_000_000.0
HOUR = 3600


@pytest.fixture(autouse=True)
def _fresh_quota():
    server_files._reset_for_tests()
    yield
    server_files._reset_for_tests()


def _age(path: Path, seconds: float) -> None:
    times = (NOW - seconds, NOW - seconds)
    if os.utime in os.supports_follow_symlinks:
        os.utime(path, times, follow_symlinks=False)
    else:  # Windows: no lstat-style utime; a link's own time is not settable there
        os.utime(path, times)


def _slot(root: Path, name: str, size: int, age: float, sub: str = "uploads") -> Path:
    slot = root / sub / name
    slot.mkdir(parents=True)
    (slot / "f.bin").write_bytes(b"x" * size)
    _age(slot / "f.bin", age)
    _age(slot, age)
    return slot


# --- 1. wide folders ----------------------------------------------------------


def test_wide_folders_are_refused(tmp_path):
    home = tmp_path / "home"
    config = home / "telegram-mcp-ag"
    config.mkdir(parents=True)
    for bad in ("/", str(home), str(config), str(home.parent)):
        problem = server_files.roots_problem([bad], home, config)
        assert problem and "слишком широкая" in problem and "отдельную пустую папку" in problem, bad


def test_dedicated_folders_are_fine(tmp_path):
    home = tmp_path / "home"
    config = home / "telegram-mcp-ag"
    config.mkdir(parents=True)
    for good in (home / "files", config / "files", tmp_path / "srv"):
        assert server_files.roots_problem([str(good)], home, config) is None


def test_symlink_to_home_is_resolved(tmp_path):
    home = tmp_path / "home"
    (home / "telegram-mcp-ag").mkdir(parents=True)
    link = tmp_path / "innocent"
    link.symlink_to(home)
    assert server_files.roots_problem([str(link)], home, home / "telegram-mcp-ag")


def test_one_wide_folder_among_good_ones_is_refused(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    assert server_files.roots_problem([str(tmp_path / "ok"), str(home)], home, home / "c")


def test_http_start_refuses_home_and_stdio_does_not_care(tmp_path):
    done = _start(tmp_path, TELEGRAM_ALLOWED_ROOTS=str(tmp_path), **_HTTP)
    assert done.returncode == 1
    assert "слишком широкая" in done.stderr and "runner-called" not in done.stdout
    assert GOOD_KEY not in _all_output(done)
    ok = _start(tmp_path, TELEGRAM_ALLOWED_ROOTS=str(tmp_path / "files"), **_HTTP)
    assert ok.returncode == 0 and "runner-called True" in ok.stdout
    stdio = _start(tmp_path, TELEGRAM_ALLOWED_ROOTS=str(tmp_path))
    assert stdio.returncode == 0 and "runner-called False" in stdio.stdout


def test_http_start_refuses_a_folder_given_as_argument(tmp_path):
    done = _start(tmp_path, "/", **_HTTP)
    assert done.returncode == 1 and "слишком широкая" in done.stderr


# --- 2. upload quota ----------------------------------------------------------


def test_quota_free_folder_gives_no_problem(tmp_path):
    assert server_files.upload_quota_problem(tmp_path, NOW) is None
    assert server_files.upload_quota_problem(None, NOW) is None


def test_quota_refuses_when_disk_is_full(tmp_path, monkeypatch):
    monkeypatch.setattr(server_files, "MAX_UPLOAD_BYTES", 10_000)
    _slot(tmp_path, "a", 64 * 1024, age=60)
    problem = server_files.upload_quota_problem(tmp_path, NOW)
    assert problem and "заполнена" in problem


def test_quota_refuses_too_many_slots_on_disk(tmp_path):
    for i in range(server_files.MAX_LIVE_SLOTS):
        _slot(tmp_path, f"s{i}", 1, age=60)
    problem = server_files.upload_quota_problem(tmp_path, NOW)
    assert problem and "слишком много" in problem


def test_quota_counts_unfilled_slots_issued_this_hour(tmp_path):
    for i in range(server_files.MAX_LIVE_SLOTS - 1):
        server_files.note_slot_issued(NOW - 10)
    assert server_files.upload_quota_problem(tmp_path, NOW) is None
    server_files.note_slot_issued(NOW - 10)
    assert server_files.upload_quota_problem(tmp_path, NOW)
    # an hour later they have expired by themselves
    assert server_files.upload_quota_problem(tmp_path, NOW + HOUR + 1) is None


def test_quota_frees_up_after_the_sweep(tmp_path, monkeypatch):
    monkeypatch.setattr(server_files, "MAX_UPLOAD_BYTES", 10_000)
    _slot(tmp_path, "old", 64 * 1024, age=3 * HOUR)
    assert server_files.upload_quota_problem(tmp_path, NOW) is None
    assert not (tmp_path / "uploads" / "old").exists()


def test_quota_does_not_follow_links(tmp_path, monkeypatch):
    monkeypatch.setattr(server_files, "MAX_UPLOAD_BYTES", 10_000)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "big").write_bytes(b"x" * 64 * 1024)
    (tmp_path / "root" / "uploads").mkdir(parents=True)
    (tmp_path / "root" / "uploads" / "link").symlink_to(outside)
    assert server_files.upload_quota_problem(tmp_path / "root", NOW) is None


_WRAP = """
import asyncio
import json
import sys
from pathlib import Path

from telegram_mcp_ag import server, server_files

root = Path(sys.argv[1])
server._runtime.SERVER_ALLOWED_ROOTS = [root]
server._limit_prepare_upload()
tool = server.mcp._tool_manager._tools["prepare_upload"]
server_files.MAX_LIVE_SLOTS = 2
out = []
for _ in range(3):
    out.append(asyncio.run(tool.fn("a.txt")))
print(json.dumps(out))
"""


def test_prepare_upload_is_limited_in_the_server(tmp_path):
    env = _env(tmp_path, TELEGRAM_MEDIA_BASE_URL="https://example.invalid", **_HTTP)
    done = _run(_WRAP, env, str(tmp_path / "files"))
    assert done.returncode == 0, done.stderr
    first, second, third = json.loads(done.stdout.strip().splitlines()[-1])
    assert json.loads(first)["url"].startswith("https://example.invalid/upload/")
    assert "url" in json.loads(second)
    assert "слишком много" in third


# --- 3. cleanup ---------------------------------------------------------------


def test_sweep_removes_old_uploads_and_downloads_only(tmp_path):
    _slot(tmp_path, "old", 1, age=2 * HOUR + 60)
    _slot(tmp_path, "new", 1, age=HOUR)
    _slot(tmp_path, "old", 1, age=2 * HOUR + 60, sub="downloads")
    _slot(tmp_path, "new", 1, age=HOUR, sub="downloads")
    old_file = tmp_path / "downloads" / "voice.ogg"
    old_file.write_bytes(b"x")
    _age(old_file, 5 * HOUR)
    elsewhere = _slot(tmp_path, "old", 1, age=9 * HOUR, sub="other")
    top = tmp_path / "keep.txt"
    top.write_text("x")
    _age(top, 9 * HOUR)

    server_files.sweep_old_files(tmp_path, NOW)

    assert not (tmp_path / "uploads" / "old").exists()
    assert (tmp_path / "uploads" / "new").exists()
    assert not (tmp_path / "downloads" / "old").exists()
    assert (tmp_path / "downloads" / "new").exists()
    assert not old_file.exists()
    assert elsewhere.exists() and top.exists()


def test_sweep_never_follows_links(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    precious = outside / "precious.txt"
    precious.write_text("x")
    _age(precious, 9 * HOUR)
    _age(outside, 9 * HOUR)
    root = tmp_path / "root"
    (root / "uploads").mkdir(parents=True)
    link = root / "uploads" / "link"
    link.symlink_to(outside)
    _age(link, 9 * HOUR)
    # the whole downloads folder is a link: left alone
    (root / "downloads").symlink_to(outside)

    server_files.sweep_old_files(root, NOW)

    assert precious.exists() and outside.exists()
    assert not link.is_symlink()  # the link itself is removed, not its target


def test_sweep_tolerates_errors_and_missing_folders(tmp_path, monkeypatch, caplog):
    server_files.sweep_old_files(tmp_path / "nothing", NOW)
    _slot(tmp_path, "a", 1, age=9 * HOUR)
    _slot(tmp_path, "b", 1, age=9 * HOUR)

    def boom(self, missing_ok=False):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "unlink", boom)
    with caplog.at_level("WARNING"):
        server_files.sweep_old_files(tmp_path, NOW)
    assert caplog.text.count("Не удалось удалить") == 2  # both files tried, neither stopped it
    assert (tmp_path / "uploads" / "a" / "f.bin").exists()


def test_sweep_uses_a_custom_downloads_name_but_not_a_path(tmp_path):
    _slot(tmp_path, "old", 1, age=9 * HOUR, sub="got")
    _slot(tmp_path, "old", 1, age=9 * HOUR, sub="downloads")
    server_files.sweep_old_files(tmp_path, NOW, "got")
    assert not (tmp_path / "got" / "old").exists()
    assert (tmp_path / "downloads" / "old").exists()
    for bad in ("../x", "D:x", "", "."):  # not a plain name: nothing but uploads is swept
        server_files.sweep_old_files(tmp_path, NOW, bad)
    assert (tmp_path / "downloads" / "old").exists()


def test_sweep_judges_each_file_not_the_folder(tmp_path):
    export = tmp_path / "downloads" / "export"
    export.mkdir(parents=True)
    fresh = export / "fresh.json"
    fresh.write_text("x")
    stale = export / "stale.json"
    stale.write_text("x")
    _age(fresh, HOUR)
    _age(stale, 9 * HOUR)
    _age(export, 9 * HOUR)  # the folder itself looks old
    nested = export / "a" / "b"
    nested.mkdir(parents=True)
    (nested / "old.bin").write_text("x")
    _age(nested / "old.bin", 9 * HOUR)
    _age(nested, 9 * HOUR)
    _age(export / "a", 9 * HOUR)
    new_empty = tmp_path / "downloads" / "just-made"
    new_empty.mkdir()
    _age(new_empty, 60)

    server_files.sweep_old_files(tmp_path, NOW)

    assert fresh.exists() and export.exists()
    assert not stale.exists()
    assert not (export / "a").exists()  # emptied and old: gone
    assert new_empty.exists()  # empty but young: kept


def test_sweep_leaves_a_linked_folder_and_what_it_points_to(tmp_path):
    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    precious = outside / "sub" / "p.txt"
    precious.write_text("x")
    _age(precious, 9 * HOUR)
    folder = tmp_path / "root" / "downloads"
    folder.mkdir(parents=True)
    (folder / "linkdir").symlink_to(outside, target_is_directory=True)
    server_files.sweep_old_files(tmp_path / "root", NOW + 10**6)  # everything is old
    assert precious.exists()


def test_quota_sweeps_only_uploads(tmp_path):
    _slot(tmp_path, "old", 1, age=9 * HOUR, sub="downloads")
    _slot(tmp_path, "old", 1, age=9 * HOUR)
    assert server_files.upload_quota_problem(tmp_path, NOW) is None
    assert not (tmp_path / "uploads" / "old").exists()
    assert (tmp_path / "downloads" / "old").exists()


@pytest.mark.parametrize(
    "name,ok",
    [("downloads", True), ("my-dl", True), ("D:x", False), ("C:", False), ("a:b", False),
     ("a/b", False), ("a\\b", False), ("..", False), (".", False), ("", False)],
)
def test_plain_name(name, ok):
    assert server_files.plain_name(name) is ok


# --- downloads only into the downloads folder -----------------------------------


def test_confined_download_path_keeps_only_the_file_name(tmp_path):
    root = tmp_path / "files"
    want = str(root / "downloads" / "x.ogg")
    for raw in ("x.ogg", "a/b/x.ogg", "../../x.ogg", "/etc/x.ogg", "a\\b\\x.ogg", str(want)):
        assert server_files.confined_download_path(raw, "d.ogg", root, "downloads") == want, raw
    # a name that is not a name falls back to the tool's own default name
    for raw in ("..", "dir/..", "D:"):
        got = server_files.confined_download_path(raw, "voice.ogg", root, "downloads")
        assert got == str(root / "downloads" / "voice.ogg"), raw
    # nothing to confine: blank (upstream's default is in the same folder) or no folder at all
    assert server_files.confined_download_path(None, "d", root, "downloads") is None
    assert server_files.confined_download_path("  ", "d", root, "downloads") == "  "
    assert server_files.confined_download_path("a/x", "d", None, "downloads") == "a/x"


def test_root_named_like_the_download_folder_is_refused(tmp_path):
    assert server_files.download_folder_problem(tmp_path / "files", "downloads") is None
    assert server_files.download_folder_problem(tmp_path / "Downloads", "downloads")
    assert server_files.download_folder_problem(tmp_path / "uploads", "downloads")
    assert server_files.download_folder_problem(tmp_path / "files", "a/b")
    assert server_files.download_folder_problem(tmp_path / "files", "")


def test_http_start_refuses_a_root_named_like_the_download_folder(tmp_path):
    done = _start(tmp_path, TELEGRAM_ALLOWED_ROOTS=str(tmp_path / "downloads"), **_HTTP)
    assert done.returncode == 1 and "как папка скачанных файлов" in done.stderr
    ok = _start(tmp_path, TELEGRAM_ALLOWED_ROOTS=str(tmp_path / "files"),
                TELEGRAM_DOWNLOAD_SUBDIR="", **_HTTP)
    assert ok.returncode == 0, ok.stderr
    bad = _start(tmp_path, TELEGRAM_ALLOWED_ROOTS=str(tmp_path / "files"),
                 TELEGRAM_DOWNLOAD_SUBDIR="x/y", **_HTTP)
    assert bad.returncode == 1


_CONFINE = """
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from telegram_mcp_ag import server

root = Path(sys.argv[1]).resolve()
root.mkdir(parents=True, exist_ok=True)
server._runtime.SERVER_ALLOWED_ROOTS = [root]
server._confine_downloads_to_folder()
from telegram_mcp.tools import media, messages

ctx = SimpleNamespace(session=None)
out = {}
for key, fn in (("media", media._resolve_writable_file_path),
                ("messages", messages._resolve_writable_file_path)):
    got, err = asyncio.run(fn(raw_path="deep/er/out.json", default_filename="d.json",
                              ctx=ctx, tool_name="export_chat_history"))
    out[key] = [str(got.relative_to(root)) if got else None, err]
print(json.dumps(out))
"""


def test_every_tool_module_resolves_into_the_download_folder(tmp_path):
    done = _run(_CONFINE, _env(tmp_path, **_HTTP), str(tmp_path / "files"))
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout.strip().splitlines()[-1])
    expect = os.path.join("downloads", "out.json")
    assert out == {"media": [expect, None], "messages": [expect, None]}
def test_cleanup_loop_runs_at_start_then_repeats_and_survives_errors(tmp_path):
    calls = []

    def fake_sweep(root, now, subdir, uploads_only=False):
        calls.append(root)
        if len(calls) == 1:
            raise OSError("boom")

    async def run():
        orig = server_files.sweep_old_files
        server_files.sweep_old_files = fake_sweep
        try:
            task = asyncio.create_task(
                server_files.cleanup_loop(lambda: tmp_path, lambda: "downloads", interval=0.01)
            )
            for _ in range(200):
                if len(calls) >= 3:
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            server_files.sweep_old_files = orig

    asyncio.run(run())
    assert len(calls) >= 3  # once at start (it failed), then again


_SERVE = """
import asyncio
import sys
from pathlib import Path

from telegram_mcp_ag import server, server_files

events = []
real_loop = server_files.cleanup_loop


async def loop(*args, **kwargs):
    events.append("cleanup-started")
    try:
        await asyncio.sleep(3600)
    except asyncio.CancelledError:
        events.append("cleanup-stopped")
        raise


server_files.cleanup_loop = loop


async def fake_serve(transport):
    await asyncio.sleep(0.05)
    events.append("served " + transport)


server._runner._serve = fake_serve
server._run_cleanup_with_server()
asyncio.run(server._runner._serve(sys.argv[1]))
print(events)
"""


def test_cleanup_task_lives_with_the_http_server_only(tmp_path):
    http = _run(_SERVE, _env(tmp_path, **_HTTP), "http")
    assert http.returncode == 0, http.stderr
    assert "['cleanup-started', 'served http', 'cleanup-stopped']" in http.stdout
    stdio = _run(_SERVE, _env(tmp_path), "stdio")
    assert "['served stdio']" in stdio.stdout


def test_http_main_wires_cleanup_quota_and_events(tmp_path):
    probe = """
import sys
import telethon

async def connect(self, *a, **k):
    raise AssertionError("no network")

telethon.TelegramClient.connect = connect
from telegram_mcp_ag import server

server._runner.main = lambda: print(
    "wired", server._runner._serve.__name__, server._server_files is not None
)
sys.argv = ["telegram-mcp-ag"]
server.main()
"""
    done = _run(probe, _env(tmp_path, **_HTTP))
    assert done.returncode == 0, done.stderr
    assert "wired serve True" in done.stdout
    stdio = _run(probe, _env(tmp_path))
    assert "wired _serve True" in stdio.stdout


# --- 4. send_local_document ----------------------------------------------------


def test_send_local_document_is_hidden_in_http_only(tmp_path):
    for mode in ("all", "read-only+send_local_document"):
        assert "send_local_document" not in _listed(tmp_path, TELEGRAM_EXPOSED_TOOLS=mode, **_HTTP)
    assert "send_local_document" in _listed(tmp_path, TELEGRAM_EXPOSED_TOOLS="all")


# --- 5. events -----------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "  ", "abc", "-5"])
def test_events_are_off_unless_asked(value):
    env = {} if value is None else {"TELEGRAM_EVENT_LOG_SIZE": value}
    assert serve_mode.events_off_by_default(env) is True
    assert env["TELEGRAM_EVENT_LOG_SIZE"] == "0"


@pytest.mark.parametrize("value", ["500", "0", " 2000 "])
def test_an_explicit_number_is_kept(value):
    env = {"TELEGRAM_EVENT_LOG_SIZE": value}
    assert serve_mode.events_off_by_default(env) is False
    assert env["TELEGRAM_EVENT_LOG_SIZE"] == value


_EVENTS = """
import sys
from telegram_mcp_ag import server
from telegram_mcp.tools import events

server._runner.main = lambda: print("size", events._EVENT_LOG_SIZE)
sys.argv = ["telegram-mcp-ag"]
server.main()
"""


def test_http_start_turns_upstream_events_off_and_keeps_an_explicit_value(tmp_path):
    off = _run(_EVENTS, _env(tmp_path, **_HTTP))
    assert off.returncode == 0, off.stderr
    assert "size 0" in off.stdout
    blank = _run(_EVENTS, _env(tmp_path, TELEGRAM_EVENT_LOG_SIZE="", **_HTTP))
    assert "size 0" in blank.stdout
    on = _run(_EVENTS, _env(tmp_path, TELEGRAM_EVENT_LOG_SIZE="300", **_HTTP))
    assert "size 300" in on.stdout
    stdio = _run(_EVENTS, _env(tmp_path))
    assert "size 2000" in stdio.stdout
