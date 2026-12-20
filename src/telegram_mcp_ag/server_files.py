"""Server mode (HTTP): what keeps the folder for files from filling up or being too wide.

Four things, all for the HTTP transport only (nothing here runs over stdio):

* ``roots_problem`` refuses a folder for files that is too wide (``/``, the home
  folder, the folder with our config or any parent of it): the key holder could
  then read or overwrite the whole account of the server's user;
* ``upload_quota_problem`` refuses a new upload link when the uploads folder is
  already full (upstream limits one file to 200 MiB and nothing else);
* ``sweep_old_files`` deletes uploads and downloads older than two hours;
* ``cleanup_loop`` runs that sweep at start and then every hour.

Nothing here talks to Telegram or to the network.
"""

import asyncio
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Iterable, List, Optional

logger = logging.getLogger("telegram_mcp_ag.server_files")

UPLOAD_SUBDIR = "uploads"
DEFAULT_DOWNLOAD_SUBDIR = "downloads"

# Files older than this go. Upstream's own upload sweep uses the same figure
# (two link lifetimes of an hour), so uploads and downloads share one threshold.
MAX_AGE_SECONDS = 2 * 3600
CLEANUP_INTERVAL_SECONDS = 3600

# Upload quota. Upstream caps one file at 200 MiB; these cap the folder.
# 1 GiB on disk: five files of the largest size, far more than the usual photos,
# voice notes and documents a chat client sends, while a leaked or abused link
# cannot fill the disk of a small server. The slot limit: every link lives an
# hour, 20 per hour is a busy day of manual use; a slot that nobody filled takes
# no disk space but would otherwise be free to mint without end. The check is
# made before a slot is handed out, so the folder can overshoot by one file
# (up to 200 MiB): accepted, the limit is for abuse, not exact accounting.
MAX_UPLOAD_BYTES = 1024**3
MAX_LIVE_SLOTS = 20
SLOT_LIFETIME_SECONDS = 3600

_issued: List[float] = []


# --- dangerous folders --------------------------------------------------------


def _resolved(value: str) -> Optional[Path]:
    try:
        return Path(value).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def roots_problem(raw_roots: Iterable[str], home: Path, config_dir: Path) -> Optional[str]:
    """Why a folder for files is too wide (symlinks resolved), or ``None`` if all are fine."""
    home_dir = _resolved(str(home))
    config = _resolved(str(config_dir))
    for raw in raw_roots:
        root = _resolved(raw)
        if root is None:
            continue
        reason = None
        if root == Path(root.anchor):
            reason = "это корень диска"
        elif home_dir is not None and root == home_dir:
            reason = "это домашняя папка"
        elif config is not None and (root == config or root in config.parents):
            reason = "в ней или в её подпапке лежит конфигурация с секретами"
        if reason:
            return (
                f"папка для файлов {raw} слишком широкая ({reason}): через неё доступ к файлам "
                "получил бы каждый, у кого есть ключ сервера. Укажите отдельную пустую папку, "
                "например TELEGRAM_ALLOWED_ROOTS=/srv/telegram-files."
            )
    return None


# --- upload quota -------------------------------------------------------------


def _is_link(path: Path) -> bool:
    is_junction = getattr(path, "is_junction", None)
    return path.is_symlink() or bool(is_junction and is_junction())


def _disk_usage(uploads: Path):
    """(bytes on disk, number of slot folders) under ``uploads``; links are not followed."""
    total = 0
    slots = 0
    try:
        entries = list(uploads.iterdir())
    except OSError:
        return 0, 0
    for slot in entries:
        if _is_link(slot) or not slot.is_dir():
            continue
        slots += 1
        for dirpath, dirnames, filenames in os.walk(slot, followlinks=False):
            for name in filenames:
                try:
                    st = os.lstat(os.path.join(dirpath, name))
                except OSError:
                    continue
                total += getattr(st, "st_blocks", 0) * 512 or st.st_size
    return total, slots


def upload_quota_problem(root: Optional[Path], now: Optional[float] = None) -> Optional[str]:
    """A text for the model if no new upload link may be handed out now; ``None`` if it may."""
    if root is None:
        return None
    now = time.time() if now is None else now
    sweep_old_files(root, now)
    _issued[:] = [t for t in _issued if now - t < SLOT_LIFETIME_SECONDS]
    used, folders = _disk_usage(root / UPLOAD_SUBDIR)
    if used >= MAX_UPLOAD_BYTES:
        return (
            "Папка загрузок на сервере заполнена "
            f"({used / 1024**2:.0f} МиБ из {MAX_UPLOAD_BYTES // 1024**2} МиБ). Новую ссылку "
            "для загрузки выдать нельзя: файлы старше двух часов удаляются сами, повторите позже."
        )
    if max(len(_issued), folders) >= MAX_LIVE_SLOTS:
        return (
            f"Выдано слишком много ссылок для загрузки (не больше {MAX_LIVE_SLOTS} за час). "
            "Новую выдать нельзя: ссылки живут час, повторите позже."
        )
    return None


def note_slot_issued(now: Optional[float] = None) -> None:
    _issued.append(time.time() if now is None else now)


def _reset_for_tests() -> None:
    _issued.clear()


# --- cleanup ------------------------------------------------------------------


def _remove(entry: Path) -> None:
    try:
        if entry.is_symlink():
            entry.unlink(missing_ok=True)  # the link itself; its target is never touched
        elif entry.is_dir():
            if _is_link(entry):  # a Windows junction
                entry.rmdir()
            else:
                shutil.rmtree(entry)
        else:
            entry.unlink(missing_ok=True)
    except FileNotFoundError:
        pass
    except OSError as error:
        logger.warning("Не удалось удалить %s: %s", entry, error)


def sweep_old_files(
    root: Path,
    now: Optional[float] = None,
    download_subdir: str = DEFAULT_DOWNLOAD_SUBDIR,
) -> None:
    """Delete entries of ``<root>/uploads`` and ``<root>/downloads`` not changed for two hours.

    Only direct entries of those two folders are looked at, by their own mtime
    (``lstat``: a link counts as itself). A folder that is itself a link is left
    alone. Any error is logged and the sweep goes on.
    """
    now = time.time() if now is None else now
    cutoff = now - MAX_AGE_SECONDS
    name = download_subdir if _plain_name(download_subdir) else DEFAULT_DOWNLOAD_SUBDIR
    for sub in (UPLOAD_SUBDIR, name):
        folder = root / sub
        try:
            if _is_link(folder) or not folder.is_dir():
                continue
            entries = list(folder.iterdir())
        except OSError as error:
            logger.warning("Не удалось прочитать %s: %s", folder, error)
            continue
        for entry in entries:
            try:
                if os.lstat(entry).st_mtime >= cutoff:
                    continue
            except FileNotFoundError:
                continue
            except OSError as error:
                logger.warning("Не удалось проверить %s: %s", entry, error)
                continue
            _remove(entry)


def _plain_name(value: str) -> bool:
    return bool(value) and value not in (".", "..") and "/" not in value and "\\" not in value


async def cleanup_loop(get_root, get_subdir, interval: float = CLEANUP_INTERVAL_SECONDS) -> None:
    """Sweep at once, then every ``interval`` seconds, until cancelled."""
    while True:
        try:
            root = get_root()
            if root is not None:
                await asyncio.to_thread(sweep_old_files, Path(root), None, get_subdir())
        except asyncio.CancelledError:
            raise
        except Exception as error:  # a failed sweep must never take the server down
            logger.warning("Очистка папки для файлов не удалась: %s", error)
        await asyncio.sleep(interval)
