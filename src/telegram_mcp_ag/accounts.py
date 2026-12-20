"""Which account a tool call goes to: the only one, the default, or a question.

Upstream's ``with_account`` answers "no account given" with a fan-out to every
account (reads) or an error (writes). Here nothing is ever asked of all accounts
at once: without ``account`` the call goes to the sole account or the default
one, and when there is neither the tool answers with a question the assistant
relays to the user.

The decision is taken at call time from ``runtime.clients`` -- the server's
source of truth about accounts (it already accounts for pool/``_NAME`` keys and
for the keys ``config.load`` threw out), and in login mode the clients are
replaced after import.
"""

import os
from functools import wraps
from typing import Callable, Iterable, Optional

from telegram_mcp import runtime as _runtime
from telegram_mcp.account_labels import canonical_account_label
from telegram_mcp.floodgate.flood_breaker import _HALF_OPEN, _OPEN

from telegram_mcp_ag import config as _config
from telegram_mcp_ag import connections as _connections

DEFAULT_ACCOUNT_ENV = "TELEGRAM_DEFAULT_ACCOUNT"

# Set on every function this module returns; the startup check looks for it.
MARK = "_telegram_mcp_ag_account_aware"

# Label of the account the running call goes to. Read by the phases that connect
# an account lazily and word failures per account.
current_account = _connections.current_account


def _labels() -> list[str]:
    return list(_runtime.clients)


def _labels_text(labels: Iterable[str]) -> str:
    return ", ".join(f"`{label}`" for label in labels)


def default_label() -> Optional[str]:
    """The configured default account, if it is one of the running accounts.

    Same reading as ``config.default_account`` (blank is "not set", the label must
    be a valid one), but silent: that function warns, and it does so once at
    startup (see server.py) rather than on every call. A label that names no
    running account is ignored, so a stale default can never send calls to an
    account that does not exist.
    """
    value = os.environ.get(DEFAULT_ACCOUNT_ENV, "").strip()
    if not value:
        return None
    try:
        label = _config.validate_label(value)
    except _config.ConfigError:
        return None
    return label if label in _runtime.clients else None


def _quoted(value: object) -> str:
    """A caller-supplied label for an answer: one short line, nothing that breaks the quoting."""
    text = " ".join(str(value).split()).replace("`", "'")
    return text if len(text) <= 40 else text[:40] + "…"


def resolve(
    account: Optional[str], readonly: bool = True
) -> tuple[Optional[str], Optional[str]]:
    """Return ``(label, None)`` for the account to use or ``(None, text)`` to answer with.

    A tool that changes something (``readonly=False``) never falls back to the
    default account when there are several: what it does is hard to take back,
    so the account has to be named in every such call.
    """
    labels = _labels()
    if account is not None and str(account).strip() != "":
        label = canonical_account_label(str(account))
        if label in _runtime.clients:
            return label, None
        return None, f"Нет аккаунта `{_quoted(account)}`. Есть: {_labels_text(labels)}."
    if not labels:
        return None, "Нет подключённых аккаунтов Telegram."
    if len(labels) == 1:
        return labels[0], None
    default = default_label() if readonly else None
    if default is not None:
        return default, None
    return None, (
        f"Укажите аккаунт (параметр account): {_labels_text(labels)}. "
        "Если из просьбы непонятно, какой — спросите пользователя."
    )


def _account_aware(fn: Callable) -> Callable:
    setattr(fn, MARK, True)
    return fn


def _breaker_trial_held(tool_name: str, label: str) -> bool:
    """Whether another call holds the breaker's trial for this pair right now.

    A trial is held only in HALF_OPEN: upstream leaves the key in
    ``_probe_in_flight`` after a trial that flooded (OPEN) or in a closed
    breaker, and ``check`` ignores such a leftover. Private names; never raises,
    False when the floodgate is off or anything looks unfamiliar.
    """
    try:
        if not _runtime._get_floodgate_enabled():
            return False
        _, breaker = _runtime._floodgate()
        key = (tool_name, label)
        return key in breaker._probe_in_flight and breaker._states.get(key) == _HALF_OPEN
    except Exception:
        return False


def _trial_granted_to_this_call(tool_name: str, label: str, held_before: bool) -> bool:
    """True when the ``check`` that just ran gave THIS call the breaker's trial.

    Call it right after ``_floodgate_defer`` returned None, with ``held_before``
    taken right before it (no ``await`` between the two, so nobody can interleave).
    In HALF_OPEN ``check`` refuses everyone while a trial is held, so a trial held
    before belongs to someone else; one that appeared (HALF_OPEN and in flight,
    not held before) was granted by this very ``check``. Never raises.
    """
    return not held_before and _breaker_trial_held(tool_name, label)


def _release_breaker_trial(tool_name: str, label: str) -> None:
    """Give back a breaker trial granted to a call that never reached Telegram.

    Only for a call that was itself granted the trial (see
    ``_trial_granted_to_this_call``): a trial held by another call is not ours.

    ``_floodgate_settle`` would count the call as a success and close an OPEN
    breaker without any evidence, so the trial is put back instead: the pair
    returns to OPEN with its (already elapsed) cooldown and the next call gets
    the trial. Nothing happens when this call holds no trial. Private names of
    upstream's breaker: pinned by SHA, covered by tests. Never raises.
    """
    try:
        if not _runtime._get_floodgate_enabled():
            return
        _, breaker = _runtime._floodgate()
        key = (tool_name, label)
        if key not in breaker._probe_in_flight:
            return
        breaker._probe_in_flight.discard(key)
        if breaker._states.get(key) == _HALF_OPEN:
            breaker._states[key] = _OPEN
    except Exception:
        pass


def with_account(
    readonly: bool = False, *, returns_chat_data: bool = False, rate_limit_error=None
):
    """Drop-in for upstream's ``with_account``, with the flags upstream passes.

    The wrapped function must take ``account`` as a keyword (it is how FastMCP
    passes it) and is always called with the canonical label of one account.
    With a single account that is the only account, so nothing changes for a
    user who has one. The chosen account is connected here, before the call, if
    it is not yet. A text instead of a call is a normal tool answer: every tool
    this wraps returns ``str``.

    What upstream's wrapper does around the single-account call is kept, since
    replacing the decorator would otherwise switch it off for every tool:

    - the floodgate: a call over the local rate limit is answered with a
      "wait N seconds" text instead of reaching Telegram, and real flood waits
      feed the per-tool breaker;
    - the chat blocklist redaction of write actions (``returns_chat_data``
      tools are reads that require an explicit account, so they are not
      redacted; here they are treated like any other non-``readonly`` tool and
      never fall back to the default account);
    - ``rate_limit_error``: a rate-limit answer is raised as this exception
      when the floodgate stops the call before it starts, and as ``ToolError``
      when Telegram limits a call already in flight, as upstream does for
      tools that must not report a deferral as a result.
    """

    # Only the initial gate can guarantee that the tool never started.
    in_flight_error = _runtime.ToolError if rate_limit_error is not None else None

    def decorator(fn: Callable):
        @wraps(fn)
        async def wrapper(*args, **kwargs):
            redaction = None if readonly or returns_chat_data else [False]
            policy_token = _runtime._chat_policy_action.set(redaction)
            try:
                label, answer = resolve(kwargs.get("account"), readonly)
                if answer is not None:
                    return answer
                if label is not None:
                    # Gated before any client work, as upstream does.
                    held_before = _breaker_trial_held(fn.__name__, label)
                    defer = _runtime._floodgate_defer(fn.__name__, label)
                    own_trial = defer is None and _trial_granted_to_this_call(
                        fn.__name__, label, held_before
                    )
                    if defer is not None:
                        seconds, suspended = defer
                        if not suspended:
                            # No call was made: release a breaker trial this check granted.
                            _runtime._floodgate_settle(fn.__name__, label, "")
                        message = _runtime._floodgate_rate_limited_message(fn.__name__, seconds)
                        return _runtime._rate_limit_reply(message, rate_limit_error)
                    kwargs["account"] = label
                    # Connected on first use, one account at a time (connections.py).
                    # The check above may have granted the one trial of a breaker: until
                    # the call really starts, leaving (cancelled, account unavailable)
                    # must give it back, or the tool answers "retry in 2 s" forever.
                    started = False
                    try:
                        unavailable = await _connections.ensure_account_ready(label)
                        if unavailable is not None:
                            return unavailable
                        started = True
                    finally:
                        if not started and own_trial:
                            _release_breaker_trial(fn.__name__, label)
                token = current_account.set(label)
                gate_token = _runtime._CURRENT_ACCOUNT.set(label)
                result = None
                try:
                    result = await fn(*args, **kwargs)
                    if redaction and redaction[0]:
                        return "Action response omitted because the chat is blocklisted."
                    return result
                except _runtime.TelegramRateLimitedError as exc:
                    result = _runtime.log_and_format_error(fn.__name__, exc)
                    return _runtime._rate_limit_reply(result, in_flight_error)
                finally:
                    if label is not None:
                        _runtime._floodgate_settle(fn.__name__, label, result)
                    _runtime._CURRENT_ACCOUNT.reset(gate_token)
                    current_account.reset(token)
            finally:
                _runtime._chat_policy_action.reset(policy_token)

        return _account_aware(wrapper)

    return decorator


def wrap_tool(tool) -> None:
    """Put an already registered tool behind :func:`with_account`.

    For upstream tools that take ``account`` but are not decorated by upstream
    (the wait tools). FastMCP computed the schema at registration, so replacing
    ``fn`` changes the behaviour and not the parameters.
    """
    if getattr(tool.fn, MARK, False):
        return
    tool.fn = with_account(readonly=True)(tool.fn)


def unwrapped_tools(tools: Iterable) -> list[str]:
    """Names of tools that take ``account`` but are not behind :func:`with_account`."""
    missing = []
    for tool in tools:
        if "account" not in (tool.parameters or {}).get("properties", {}):
            continue
        if not getattr(tool.fn, MARK, False):
            missing.append(tool.name)
    return sorted(missing)


def ensure_all_wrapped(tools: Iterable) -> None:
    """Refuse to start if an ``account`` tool could still fan out to every account.

    Protects against an upstream bump quietly adding a tool (or dropping a
    decorator) that polls all accounts without being asked.
    """
    missing = unwrapped_tools(tools)
    if missing:
        raise RuntimeError(
            "telegram-mcp-ag: these tools take `account` but are not behind the "
            "account selection and could query every account at once: "
            + ", ".join(missing)
        )



def describe_accounts() -> str:
    """One line per account: label, default mark, state. Never goes to the network.

    A connected account shows the name and @username taken when it connected (no
    phone); an account that is not connected yet is not connected by this call;
    an account that dropped out says why and, if it needs a new login, how.
    """
    default = default_label()
    lines = []
    for label in _labels():
        head = f"{label} (по умолчанию)" if label == default else label
        failed = _connections.failure(label)
        if _connections.is_ready(label):
            who = _connections.profile(label)
            status = "подключён" + (f": {who}" if who else "")
        elif _connections.is_connecting(label):
            status = "подключается сейчас"
        elif failed is not None:
            status = "недоступен. " + _connections.unavailable_text(label, failed)
        else:
            status = "ещё не подключался (подключится при первом обращении к нему)"
        lines.append(f"{head} -- {status}")
    return "\n".join(lines) if lines else "Нет настроенных аккаунтов Telegram."
