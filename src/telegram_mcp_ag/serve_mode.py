"""Server mode: one process serving MCP over HTTP instead of stdio.

The transport itself is upstream's (``runner.main`` reads ``MCP_TRANSPORT``,
``MCP_HOST``, ``MCP_PORT`` and the ``--transport`` flags). What is added here is
what must hold *before* it starts: a long access key (upstream runs without any
check when the key is not set), an already logged-in session (the QR login runs
over stdio only) and no second network transport. Nothing here talks to Telegram,
and the key is never printed, logged or put in a message, not even a part of it.
"""

import argparse
import os
import sys
from typing import Optional

TOKEN_ENV = "TELEGRAM_MCP_HTTP_TOKEN"
TRANSPORT_ENV = "MCP_TRANSPORT"

# Upstream's own bounds (telegram_mcp.transport.auth.StaticTokenVerifier).
MIN_TOKEN_LENGTH = 32

_KEY_COMMAND = 'python3 -c "import secrets; print(secrets.token_urlsafe(48))"'


def _cli_transport(argv) -> str:
    """The ``--transport`` flag the way upstream reads it; ``stdio`` when absent."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--transport")
    # Same tolerance as upstream: unknown arguments (folders) are not our business.
    parsed, _unknown = parser.parse_known_args(list(argv or []))
    return (parsed.transport or "stdio").lower()


def effective_transport(argv=None, environ=None) -> str:
    """The transport upstream will end up using.

    Upstream's ``main`` copies the flag into ``MCP_TRANSPORT`` unless it is
    ``stdio`` (the flag's default), so an explicit ``--transport stdio`` does not
    beat ``MCP_TRANSPORT=http``. Same rule here.
    """
    env = os.environ if environ is None else environ
    cli = _cli_transport(argv if argv is not None else [])
    if cli != "stdio":
        return cli
    value = (env.get(TRANSPORT_ENV) or "").strip().lower()
    return value or "stdio"


def is_http() -> bool:
    """Whether this process serves over HTTP (read at call time, for user-facing texts)."""
    return (os.environ.get(TRANSPORT_ENV) or "").strip().lower() == "http"


def token_problem(value: Optional[str]) -> Optional[str]:
    """What is wrong with the access key, in words that do not repeat it; ``None`` if fine."""
    if value is None or not value.strip():
        return (
            f"не задан ключ доступа {TOKEN_ENV}. В серверном режиме он обязателен всегда, "
            "даже если сервер слушает только 127.0.0.1: обратный прокси пересылает внешние "
            "запросы на тот же порт. Добавьте в ~/telegram-mcp-ag/config.env строку "
            f"{TOKEN_ENV}=<длинный случайный ключ>. Сгенерировать ключ: {_KEY_COMMAND}"
        )
    if any(not 33 <= ord(ch) <= 126 for ch in value):
        return (
            f"в ключе доступа {TOKEN_ENV} есть пробелы, переводы строк или символы вне "
            "печатного ASCII. Ключ должен состоять только из латинских букв, цифр и знаков "
            f"без пробелов. Сгенерировать новый: {_KEY_COMMAND}"
        )
    if len(value) < MIN_TOKEN_LENGTH:
        return (
            f"ключ доступа {TOKEN_ENV} слишком короткий: нужно не меньше {MIN_TOKEN_LENGTH} "
            f"символов. Сгенерировать подходящий: {_KEY_COMMAND}"
        )
    return None


def startup_problem(transport: str, token: Optional[str], has_session: bool) -> Optional[str]:
    """Why the server must not start in this mode, or ``None``. ``stdio`` is never refused here."""
    if transport == "stdio":
        return None
    if transport != "http":
        return (
            f"транспорт `{transport}` не поддерживается: серверный режим работает по HTTP "
            f"(MCP_TRANSPORT=http), обычный запуск — по stdio (MCP_TRANSPORT не задан)."
        )
    problem = token_problem(token)
    if problem:
        return problem
    if not has_session:
        return (
            "в серверном режиме нужна готовая сессия Telegram: вход по QR в чате здесь не "
            "работает, а страница QR открылась бы на машине сервера. Сначала войдите в "
            "терминале этой машины командой telegram-mcp-ag-login, затем запустите службу снова."
        )
    return None


# config.load() copies blank values from config.env into the environment; upstream
# reads them as "" (MCP_HOST= would listen on every interface, MCP_PORT= is a
# ValueError, MCP_TRANSPORT= breaks even stdio). A blank value means "not set".
BLANKABLE_ENV = (
    "MCP_TRANSPORT",
    "MCP_HOST",
    "MCP_PORT",
    "MCP_ALLOWED_HOSTS",
    "MCP_ALLOWED_ORIGINS",
)


def drop_blank_settings() -> None:
    for name in BLANKABLE_ENV:
        value = os.environ.get(name)
        if value is not None and not value.strip():
            del os.environ[name]


def drop_default_download_root(default_root) -> None:
    """In the server mode the folder for files is the operator's explicit choice.

    The installers' default (``<Downloads>/Telegram``) is meant for a desktop
    where the client names its own folders; on a server it would silently open a
    folder nobody picked. The same value set by hand is dropped too: use another path.
    """
    value = os.environ.get("TELEGRAM_ALLOWED_ROOTS", "").strip()
    if value and value == str(default_root):
        del os.environ["TELEGRAM_ALLOWED_ROOTS"]


EVENT_LOG_ENV = "TELEGRAM_EVENT_LOG_SIZE"


def events_off_by_default(environ=None) -> bool:
    """MCP events and webhook subscriptions are off in the server mode unless asked for.

    Upstream turns them on whenever ``TELEGRAM_EVENT_LOG_SIZE`` is not set
    (default 2000) and 0 turns them off, independently of ``TELEGRAM_EXPOSED_TOOLS``.
    Not set or blank (invariant 7) or not a non-negative number -> 0. A number the
    operator wrote is kept. Returns whether the value was forced to 0.
    """
    env = os.environ if environ is None else environ
    raw = (env.get(EVENT_LOG_ENV) or "").strip()
    try:
        if raw and int(raw) >= 0:
            return False
    except ValueError:
        pass
    env[EVENT_LOG_ENV] = "0"
    return True


def check_or_exit(argv, has_session: bool, cleanup=None) -> str:
    """Resolve the transport, refuse a start that is not safe, and return the transport.

    Also writes the resolved transport to ``MCP_TRANSPORT`` so that texts read the
    same value upstream will use.
    """
    drop_blank_settings()
    transport = effective_transport(argv)
    problem = startup_problem(transport, os.environ.get(TOKEN_ENV), has_session)
    if problem:
        if cleanup is not None:
            cleanup()
        print(f"telegram-mcp-ag: {problem}", file=sys.stderr)
        sys.exit(1)
    if transport != "stdio":
        os.environ[TRANSPORT_ENV] = transport
    if transport == "http":
        # Upstream's own switch; it works only when server folders exist, so
        # server.py also replaces the lookup itself (see _server_folders_only).
        os.environ["TELEGRAM_SERVER_ROOTS_ONLY"] = "1"
    return transport
