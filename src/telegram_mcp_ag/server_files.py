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
from pathlib import Path, PureWindowsPath
from typing import Iterable, List, Optional

logger = logging.getLogger("telegram_mcp_ag.server_files")

UPLOAD_SUBDIR = "uploads"
DEFAULT_DOWNLOAD_SUBDIR = "downloads"

# Files older than this go. Upstream's own upload sweep uses the same figure
# (two link lifetimes of an hour), so uploads and downloads share one threshold.
MAX_AGE_SECONDS = 2 * 3600
CLEANUP_INTERVAL_SECONDS = 3600

# Upload quota. Upstream caps one file at 200 MiB; these cap the folder.
# A link is minted before any bytes arrive (the slot folder appears on the PUT),
# so the 1 GiB check sees only what is on disk at the moment a link is issued.
# The real bound is therefore the number of links: 20 per hour, each up to
# 200 MiB, about 4 GiB in the worst hour; the two-hour cleanup removes it. The
# owner accepts this rather than restricting everyday use: the limits are against
# abuse, not exact accounting. A slot nobody filled takes no disk space but
# still counts against the 20.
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
    sweep_old_files(root, now, uploads_only=True)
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


def _unlink_link_or_file(path: Path) -> None:
    try:
        if _is_link(path) and not path.is_symlink():  # a Windows junction
            path.rmdir()
        else:
            path.unlink(missing_ok=True)  # a file, or the link itself (never its target)
    except FileNotFoundError:
        pass
    except OSError as error:
        logger.warning("Не удалось удалить %s: %s", path, error)


def _older(path, cutoff: float) -> bool:
    try:
        return os.lstat(path).st_mtime < cutoff
    except FileNotFoundError:
        return False
    except OSError as error:
        logger.warning("Не удалось проверить %s: %s", path, error)
        return False


def _sweep_folder(folder: Path, cutoff: float) -> None:
    """Per-file: delete files and links older than the cutoff, then folders left empty.

    A folder is removed only when it is itself older than the cutoff (judged
    before its content was touched), so one just created is kept. Links and
    junctions are never entered; the link itself is deleted when it is old.
    """
    try:
        if _is_link(folder) or not folder.is_dir():
            return
    except OSError as error:
        logger.warning("Не удалось прочитать %s: %s", folder, error)
        return
    stale_dirs = []
    for dirpath, dirnames, filenames in os.walk(folder, followlinks=False, onerror=None):
        here = Path(dirpath)
        if here != folder and _older(here, cutoff):
            stale_dirs.append(here)
        for name in list(dirnames):
            child = here / name
            if _is_link(child):
                dirnames.remove(name)
                if _older(child, cutoff):
                    _unlink_link_or_file(child)
        for name in filenames:
            child = here / name
            if _older(child, cutoff):
                _unlink_link_or_file(child)
    for stale in reversed(stale_dirs):  # deepest first
        try:
            stale.rmdir()
        except FileNotFoundError:
            pass
        except OSError:  # not empty: something fresh is inside
            pass


def sweep_old_files(
    root: Path,
    now: Optional[float] = None,
    download_subdir: str = DEFAULT_DOWNLOAD_SUBDIR,
    uploads_only: bool = False,
) -> None:
    """Delete what has not changed for two hours in ``<root>/uploads`` and ``<root>/<download_subdir>``.

    Judged per file (``lstat`` mtime), so a folder with fresh files inside survives.
    Never leaves those two folders. Any error is logged and the sweep goes on.
    ``download_subdir`` must be a plain folder name (checked at start); anything
    else is skipped rather than guessed.
    """
    now = time.time() if now is None else now
    cutoff = now - MAX_AGE_SECONDS
    subs = [UPLOAD_SUBDIR]
    if not uploads_only and plain_name(download_subdir) and download_subdir != UPLOAD_SUBDIR:
        subs.append(download_subdir)
    for sub in subs:
        _sweep_folder(root / sub, cutoff)


def plain_name(value: str) -> bool:
    """A single file or folder name: no separators, no drive, no ``:`` (Windows ``D:x``)."""
    if not value or value in (".", ".."):
        return False
    if "/" in value or "\\" in value or ":" in value:
        return False
    return not PureWindowsPath(value).drive


def download_folder_problem(first_root: Optional[Path], subdir: str) -> Optional[str]:
    """Why downloads cannot be kept in a folder of their own (so cleanup would be unsafe)."""
    if not plain_name(subdir):
        return (
            f"TELEGRAM_DOWNLOAD_SUBDIR=\"{subdir}\" не годится: в серверном режиме это должно быть "
            "простое имя папки внутри папки для файлов (по умолчанию downloads)."
        )
    if first_root is not None and first_root.name.lower() in (subdir.lower(), UPLOAD_SUBDIR):
        return (
            f"первая папка для файлов называется {first_root.name}, как папка скачанных файлов: "
            "апстрим тогда пишет прямо в неё, а очистка раз в 2 часа тронула бы весь её "
            "каталог. Назовите папку для файлов иначе или задайте другое "
            "TELEGRAM_DOWNLOAD_SUBDIR."
        )
    return None


def confined_download_path(
    raw_path: Optional[str], default_filename: str, root: Optional[Path], subdir: str
) -> Optional[str]:
    """Where a download named ``raw_path`` goes: always straight into ``<root>/<subdir>``.

    Only the last component of the name the client gave is kept; directories are
    dropped, so nothing lands where the cleanup never looks. No name -> ``None``
    (upstream's own default lands in the same folder). Without a root there is
    nothing to confine: upstream answers that no folder is configured.
    """
    if root is None or not raw_path or not raw_path.strip():
        return raw_path
    name = Path(raw_path.strip().replace("\\", "/")).name
    if not plain_name(name):
        name = Path(default_filename.replace("\\", "/")).name
    return str(root / subdir / name)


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
