# Фаза 01: PR в апстрим — лимит на расшифровку во FloodGate

**Цель фазы.** В `chigwell/telegram-mcp` нативная расшифровка (`messages.transcribeAudio`)
идёт под своей категорией FloodGate (9 запросов за 32 с на аккаунт), каждый запрос берёт слот,
а готовый текст ждётся из `UpdateTranscribedAudio` вместо опроса каждые 2 с. Без этого
фаза 02 (наш сервер) не может брать слот общей категории, а апстрим сам упирается в FloodWait.

Решения с обоснованием — [`01-decisions.md`](01-decisions.md) (Р-1…Р-7; доработка по ревью
автора апстрима — Р-8…Р-12, раздел «Доработка по ревью автора (чаты 4–6)» ниже). Общий план —
[`PLAN.md`](PLAN.md), фаза 01.

## Где работать

- Клон форка `agroznykh/telegram-mcp` (локальный путь даст оркестратор). Remote `upstream` =
  `chigwell/telegram-mcp`, `origin` = форк.
- Рабочую копию и существующие ветки клона не трогать (там может быть ветка `scratch-read`).
  Работать в **отдельном `git worktree`** на новой ветке
  `feat/transcribe-floodgate` от свежего `upstream/main`:
  `git fetch upstream && git worktree add <путь> -b feat/transcribe-floodgate upstream/main`.
  Чаты 2–3 продолжают в том же worktree.
- Окружение: `uv sync --locked` в worktree (Python 3.13 из `.python-version`), тесты —
  `uv run --locked pytest ...`.
- Коммиты и всё, что уйдёт в апстрим, — **на английском**, conventional commits, как в истории
  апстрима (`feat(...)`, `fix(...)`). Трейлер коммитов:
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` — как в прошлых наших PR (если в
  задании оркестратора другой трейлер — по заданию).

## Что входит

- Категория FloodGate `transcribe` 9/32 с с комментарием-источником (Р-2).
- Слот этой категории перед **каждым** `TranscribeAudioRequest` в
  `telegram_mcp/transcription.py::_transcribe_via_telegram`; нет слота — запрос не уходит,
  ответ — штатный FloodGate (Р-3).
- `prefetch_transcripts` останавливается после первого отказа по слоту (Р-3).
- Ожидание `UpdateTranscribedAudio` (до 30 с) и один запасной запрос вместо опроса
  `_POLL_ATTEMPTS`×`_POLL_INTERVAL_SECONDS` (Р-4).
- Тесты без сети в стиле апстрима; правка затронутых старых тестов.
- Ветка в форке и текст описания PR в этом файле.

## Что не входит

- Открытие PR — после «ок» владельца, отправляет оркестратор.
- Наш сервер, скилл, версия, `CHANGELOG.md` проекта — фаза 02.
- Ловля FloodWait по сообщениям, `retry_after`, остаток id, обрезка 4096 знаков,
  `MSG_VOICE_TOO_LONG`-тексты — это наш сервер, фаза 02; в апстриме эти пути не трогаем.
- ~~Учёт внутренних повторов Telethon (Р-5).~~ — по ревью автора входит: Р-9, чат 5.
- ~~Общий бюджет времени авто-расшифровки при чтении~~ — по ревью автора входит: Р-8, чат 4.
- Новые `*_SPEC` в вендоренном `telegram_mcp/floodgate/rate_limit_gate.py` (Р-2).
- Изменение `@flood_category` инструмента `transcribe_voice` (остаётся `default`, Р-2).

## Опирается на

- Исследование `docs/voice-transcription-strategy.md` (в нашем проекте): §2 эксперименты 2–4
  (лимит 10 за ~31 с, обновления, время готовности, потеря 1 из 28), §3 (бюджет 9/32,
  запасной запрос через ~30 с).
- Код апстрима `upstream/main` = `7800be1` (v3.5.32). Если `upstream/main` ушёл вперёд —
  работать от свежего, сверить ключевые места ниже.

### Что есть в коде апстрима (проверено 16.12.2026)

- `transcription.py::_transcribe_via_telegram(cl, entity, msg)`: `account_is_premium` →
  `get_input_entity` → `TranscribeAudioRequest`; пока `pending` — `sleep(2)` и повтор, до
  `_POLL_ATTEMPTS = 10` раз (до 11 запросов на сообщение). Слоты не берутся. Ошибки →
  `{"status": "error", "error": str(e), "exception": e}`; premium-ошибки первого запроса →
  `premium_required`. Модульный docstring: «must be polled».
- Вызывающие: `transcribe_cached` (кэш + замок на `(chat, message, engine)`) ← `transcribe_voice`
  (`tools/messages.py`, передаёт `result["exception"]` в `log_and_format_error`),
  `view_video` → `_video_transcript` (`tools/media.py`, только кружки и только движок
  `telegram`, тоже `log_and_format_error`), `prefetch_transcripts` (режим `auto`, бюджет
  `TranscribeBudget` 5 голосовых / 300 с, `except Exception: continue`).
- Движок по умолчанию в апстриме — `groq`; `telegram` — по выбору.
- `runtime.py`:
  - `_floodgate()` строит `TelegramRateLimitGate(category_limits={"resolve_guard": ...},
    flood_backoff=True)` — сюда добавляется `transcribe`.
  - `try_floodgate_budget_admission(account, category) -> Optional[float]` — слот на отдельный
    запрос внутри инструмента; при `TELEGRAM_FLOODGATE=0` → `None`; любая ошибка → `None`
    (fail open) **с предупреждением в лог**.
  - `_CURRENT_ACCOUNT` (ContextVar) — метка аккаунта текущего вызова, ставит `with_account`.
  - `_check_resolve_floodgate()` — образец: нет метки → ничего не делать; есть отказ →
    `raise TelegramRateLimitedError(label, "resolve_guard", wait)`.
  - `log_and_format_error`: `TelegramRateLimitedError` → `_floodgate_rate_limited_message(
    function_name, error.retry_after_sec)` + одна строка WARNING
    «Floodgate defers internal operation; returning a rate-limit reply.»
- `floodgate/rate_limit_gate.py`: `RateLimitSpec(max_calls, window_sec, jitter_sec=None → 5%
  окна, sustained_*)`; `try_acquire(phone, category)` для неизвестной категории молча берёт
  `default` (1000/60); отказ слот не тратит; `snapshot(phone)["categories"]` показывает
  категории.
- Образцы слота внутри инструмента: `tools/stories.py::_fill_skipped`
  (`try_floodgate_budget_admission(_CURRENT_ACCOUNT.get(), "history")`),
  `tools/events.py` (~стр. 842, `get_messages_after_batch`).
- Образец raw-обработчика: `folder_allowlist.install` —
  `client.add_event_handler(cb, events.Raw(types=_FOLDER_UPDATES))`.
- Тесты: `tests/conftest.py` — автофикстура `_reset_floodgate` сбрасывает гейт и breaker между
  тестами; `transcript_cache_dir`. `tests/test_transcription.py` — `_FakeTelegramClient`
  (только `get_input_entity` и `__call__`), тесты `..._polls_until_ready`,
  `..._gives_up_after_poll_budget_and_degrades` (патчит `_POLL_ATTEMPTS`).
  `tests/test_voice_transcripts.py` — `_TranscribingClient(pending_polls, final)`,
  `_transcribe_with` (патчит `_POLL_INTERVAL_SECONDS`, вызывает `transcribe_voice` с
  `account=None`, `runtime.clients` пуст → метки нет), параметр `while_polling`
  (`pending_polls=2`), `_assert_private_context_stays_out` требует **ровно одну** строку лога.
- Тесты образца для гейта: `tests/test_floodgate_gate.py` (поддельные часы `_Clock`,
  `_no_jitter`).

## Факты из документации (проверено 16.12.2026)

- `messages.transcribeAudio(peer, msg_id) → messages.TranscribedAudio`; ошибки:
  `MSG_ID_INVALID`, `MSG_VOICE_MISSING`, `MSG_VOICE_TOO_LONG`, `PEER_ID_INVALID`,
  `PREMIUM_ACCOUNT_REQUIRED` (403), `TRANSCRIPTION_FAILED`
  (https://core.telegram.org/method/messages.transcribeAudio).
- Ответ с флагом `pending`, пока расшифровка идёт; дальше приходят `updateTranscribedAudio`
  «with the same `transcription_id` returned» в первом ответе; лимитов частоты и советов по
  опросу в документации нет (https://core.telegram.org/api/transcribe).
- `updateTranscribedAudio`: `pending` («further updateTranscribedAudio about it will be sent»),
  `peer`, `msg_id`, `transcription_id`, `text`
  (https://core.telegram.org/constructor/updateTranscribedAudio).
- Telethon 1.45.0 (исходники в `.venv` клона):
  - `types.UpdateTranscribedAudio(peer, msg_id, transcription_id, text, pending=None)`,
    `types.messages.TranscribedAudio(transcription_id, text, pending=None, trial_remains_num=None,
    trial_remains_until_date=None)`.
  - `client.add_event_handler(callback, event)` / `client.remove_event_handler(callback, event)`
    (`client/updates.py`); `events.Raw(types=...)` фильтрует по типу. Что обработчик
    действительно получает `UpdateTranscribedAudio` на Telethon 1.45, проверено вживую в
    исследовании (эксперименты 3–4).
  - `_call` (`client/users.py`): на `FLOOD_WAIT_X` с `X <= self.flood_sleep_threshold` спит и
    повторяет сам; на `ServerError`/`InterdcCallError`/`TimedOut` — до `request_retries` (5)
    повторов через 2 с; после флуда запоминает `_flood_waited_requests[CONSTRUCTOR_ID]` и
    следующие такие запросы в процессе отбивает локально. Аргумент `flood_sleep_threshold` у
    `__call__` до `_call` не доходит. Следствие — Р-5.

## Инварианты

- Слот — только для движка `telegram` и только перед `TranscribeAudioRequest`; движки
  groq/openai/whisper слотов `transcribe` не тратят.
- Каждый уходящий `TranscribeAudioRequest` (первый и запасной) — ровно один слот, взятый
  **непосредственно перед** запросом; отказ — запроса нет.
- Нет метки аккаунта (`_CURRENT_ACCOUNT.get()` пуст) → слот не берётся, без записи в лог.
- Отказ по слоту и любая ошибка не попадают в кэш расшифровок.
- Чтение истории (prefetch) не падает от отказа по слоту.
- Промежуточный текст (`pending=True`) никогда не отдаётся как готовый.
- Обработчик обновлений снимается на любом выходе, включая исключение и отмену.
- В ответах и логах — ни id чатов/сообщений, ни текста исключений (существующие проверки
  `_assert_private_context_stays_out` должны оставаться зелёными).
- Значения категории — 9 за 32 с; не менять без новых измерений.

## Ловушки

- `try_acquire` с опечаткой в категории молча идёт в `default` (1000/60) — имя категории
  держать в одной константе; тест проверяет, что 10-й запрос отказан (`rate_limit_gate.py`).
- `try_floodgate_budget_admission(None, ...)` не падает, но пишет WARNING «Floodgate RPC budget
  check failed» — ломает тесты с «ровно одной строкой лога». Проверять метку до вызова
  (`runtime.py`, `_check_resolve_floodgate`).
- Обновление может прийти раньше, чем `await cl(request)` вернёт ответ. Обработчик ставить до
  запроса и копить итоговые обновления; сопоставлять по `transcription_id` после ответа (Р-4).
- Тот же клиент обслуживает параллельные вызовы: обработчик фильтрует по своему
  `transcription_id`, чужие обновления игнорирует.
- `asyncio.wait_for(..., timeout)` при отмене снаружи (таймаут инструмента
  `TELEGRAM_TOOL_TIMEOUT_SECONDS`, 55 с) — снимать обработчик в `finally`.
- Старые поддельные клиенты тестов не умеют `add_event_handler`/`remove_event_handler` —
  дописать в фейки, а не обходить в коде проверкой `hasattr`.
- `jitter` гейта: к отказу добавляется случайное `0…1,6 с`; в тестах на число секунд —
  `>=`/диапазон или поддельный гейт с `jitter_func`.
- Автофикстура `_reset_floodgate` сбрасывает уже созданный гейт; тест, который подменяет
  `runtime._floodgate_gate`, делает это через `monkeypatch`.
- В апстриме открыты старые PR, задевающие `transcription.py` (#403, #361). Перед пушем —
  `git fetch upstream && git rebase upstream/main`.
- Flake8 в CI апстрима: `--select=E9,F63,F7,F82,F401,F841`, black line-length 99
  (`.pre-commit-config.yaml`, `.flake8`).

## Задачи

### Чат 1 — категория и слот на каждый запрос

- [ ] Worktree и ветка `feat/transcribe-floodgate` от свежего `upstream/main` (см. «Где
      работать»); записать SHA базы в «Итог реализации».
- [ ] `runtime._floodgate()`: категория `transcribe` — `RateLimitSpec(max_calls=9,
      window_sec=32.0)` в `category_limits` рядом с `resolve_guard`; комментарий-источник
      (английский, в духе `HISTORY_SPEC`): measured boundary — 10 `messages.transcribeAudio`
      per ~31 s per account, the 11th gets `FLOOD_WAIT_X` where X is the rest of the window;
      cached and fresh recordings, short and long, count alike; 9/32 keeps one request and
      ~1 s of margin; Telegram does not publish this quota.
- [ ] Имя категории — одна константа; `transcription.py` берёт слот через неё.
- [ ] `_transcribe_via_telegram`: перед каждым `TranscribeAudioRequest` (первым и каждым
      повтором старого опроса) — слот: метка `_CURRENT_ACCOUNT.get()`; пусто → без слота;
      `wait = try_floodgate_budget_admission(label, <категория>)`; `wait` → вернуть
      `{"status": "error", "error": <короткий текст без id>, "exception":
      TelegramRateLimitedError(label, <категория>, wait)}` без запроса. Слот — после проверки
      Premium и `get_input_entity`, непосредственно перед запросом.
- [ ] `prefetch_transcripts`: если `transcribe_cached` вернул `exception` типа
      `TelegramRateLimitedError` — прекратить цикл (return), чтение продолжается.
- [ ] Тесты (`tests/test_transcription.py`, при необходимости `tests/test_voice_transcripts.py`):
  - категория есть в `runtime._floodgate()[0].snapshot(label)["categories"]` с 9/32;
  - 9 запросов проходят, 10-й в окне — отказ, запроса нет (`client.calls` не растёт);
    после сдвига часов окна — снова проходит (поддельный гейт с часами);
  - категория независима: занятый `transcribe` не мешает `default`/`history`, и наоборот;
  - отказ на повторе опроса (окно кончилось посреди `pending`) — запросов больше нет, ответ —
    отказ, в кэше пусто;
  - `transcribe_voice` при отказе отвечает `Rate limit exceeded (FloodGate)` с секундами и
    `Do NOT retry immediately`, без id и без `TranscribeAudioRequest`, одна строка лога;
  - без метки аккаунта — запрос уходит, в логе нет «budget check failed»;
  - `TELEGRAM_FLOODGATE=0` — слоты не берутся;
  - движок `groq` не тратит слоты `transcribe`;
  - prefetch: отказ по слоту → цикл остановлен (следующие голосовые не трогаются),
    исключения нет; листинг возвращает сообщения со статусом `pending`.
- [ ] Прогон: `uv run --locked pytest tests/test_transcription.py tests/test_voice_transcripts.py
      tests/test_transcript_cache_readonly.py tests/test_floodgate_gate.py
      tests/test_floodgate_breaker.py tests/test_view_video.py`; `uv run --locked black --check`
      и `uv run --locked flake8 --select=E9,F63,F7,F82,F401,F841` на изменённых файлах.
- [ ] Коммит(ы), например `feat(transcription): pace native transcription with a floodgate
      category`.
- [ ] Код-ревью: запустить отдельного агента на Opus; он вызывает
      `/code-review xhigh <первый коммит чата>^..<последний> --max-findings 8`. Принятые
      находки исправить отдельным коммитом; отклонённые — с причиной в «Итог реализации».
- [ ] Отметить чат 1 в «Итог реализации», закоммитить ветку (не пушить).

### Чат 2 — ожидание `UpdateTranscribedAudio` вместо опроса

- [ ] `_transcribe_via_telegram` по схеме Р-4:
      временный обработчик `events.Raw(types=types.UpdateTranscribedAudio)` на `cl` до
      первого запроса; копит итоговые (`pending` ложно) обновления по `transcription_id` и
      будит ожидающего; слот → запрос; ответ не `pending` → `ok`; иначе ждать итог со своим
      `transcription_id` до `_UPDATE_WAIT_SECONDS = 30.0`; не дождались → слот → один
      запасной запрос; не `pending` → `ok`, иначе — ещё раз проверить накопленное, затем
      `{"status": "pending"}`; `finally` — `remove_event_handler`.
- [ ] Ошибки запасного запроса — как сейчас у повторов опроса (`error` + `exception`);
      premium-маппинг — только для первого запроса, как сейчас.
- [ ] Удалить `_POLL_ATTEMPTS`, `_POLL_INTERVAL_SECONDS`; обновить docstring функции
      (`...comes back pending=True; the final text arrives as updateTranscribedAudio...`) и
      модульный docstring («must be polled»). Комментарий у `_UPDATE_WAIT_SECONDS` — откуда 30 с.
- [ ] Поддельные клиенты (`_FakeTelegramClient`, `_TranscribingClient`):
      `add_event_handler`/`remove_event_handler`, возможность выдать обновление до ответа,
      после ответа или не выдать вовсе; `_transcribe_with` патчит `_UPDATE_WAIT_SECONDS`
      вместо `_POLL_INTERVAL_SECONDS`.
- [ ] Переписать старые тесты опроса: `..._polls_until_ready` → «ждёт обновления, 1 запрос»,
      `..._gives_up_after_poll_budget...` → «обновления нет, запасной `pending` → `pending`,
      2 запроса»; параметр `while_polling` → «на запасном запросе» (число запросов 1/2).
- [ ] Новые тесты:
  - готово первым ответом → 1 запрос, обработчик снят;
  - `pending` → итоговое обновление → `ok` с его текстом, 1 запрос;
  - обновление пришло **до** ответа на запрос → не потеряно;
  - промежуточные обновления (`pending=True`, текст) не принимаются за итог;
  - обновление с чужим `transcription_id` игнорируется;
  - обновления нет → запасной запрос готов → `ok`, 2 запроса;
  - обновления нет → запасной `pending` → `pending`, 2 запроса, в кэше пусто;
  - отказ по слоту на запасном запросе → FloodGate-ответ, запроса нет;
  - `FloodWaitError` на запасном запросе → прежний FloodWait-ответ;
  - обработчик снят при ошибке, при отказе по слоту и при отмене задачи во время ожидания;
  - два параллельных вызова на разные сообщения одного клиента получают каждый свой текст;
  - `TELEGRAM_TRANSCRIBE=auto`: prefetch с обновлением кэширует текст.
- [ ] Прогон тех же файлов, что в чате 1, black, flake8.
- [ ] Коммит, например `feat(transcription): wait for updateTranscribedAudio instead of
      polling`.
- [ ] Код-ревью: отдельный агент на Opus,
      `/code-review xhigh <первый коммит чата>^..<последний> --max-findings 10`; находки — как
      в чате 1.
- [ ] Отметить чат 2 в «Итог реализации», закоммитить (не пушить).

### Чат 3 — полный прогон, пуш, текст PR

- [ ] `git fetch upstream && git rebase upstream/main`; при конфликтах — разрешить, прогнать
      файлы из чата 1.
- [ ] Полный прогон тестов апстрима **один раз**: `uv run --locked pytest -q`. Известно:
      15 падений в `tests/test_event_streams.py` есть и на чистом `main`. Если падает что-то
      ещё — проверить на чистом `upstream/main` в отдельном worktree; наше — чинить (коммит +
      ревью с `--max-findings 6`), чужое — записать.
- [ ] `uv run --locked black --check` и flake8 на изменённых файлах.
- [ ] `git push -u origin feat/transcribe-floodgate`. **PR не открывать.**
- [ ] Написать описание PR (английский) в раздел «Описание PR» ниже по образцу #617/#634:
      `## What`, `## Why`, `## Behaviour`, `## Not covered

- An actual `FLOOD_WAIT` from Telegram is not fed back into the `transcribe` category of the gate. Telethon's own flood cache is filled and prefetch stops, but the gate's budget is not reduced.
- `FloodGate` limits for other engines or for `get_me`/`get_input_entity` are unchanged.

## Tests`; цифры прогона
      («N passed, 15 failed — the 15 are all in `tests/test_event_streams.py` and fail the same
      way on a clean `main`»); black/flake8. Без личных путей, без ссылок на наш проект и
      исследование как на документ — факты измерений пересказать (лимит, окно, 28 свежих за
      65 с без флуда, 1 из 28 обновлений не пришло). Заголовок PR — отдельной строкой.
      Концовка: `🤖 Generated with [Claude Code](https://claude.com/claude-code)`.
- [ ] Заполнить «Итог реализации», в `PLAN.md` статус «фаза 01 — ветка готова, PR ждёт ок
      владельца»; закоммитить эти два файла в `main` проекта `telegram-mcp-ag` и запушить.

## Критерии приёмки

- [ ] При 9 запросах расшифровки за 32 с на аккаунт → 10-й не уходит в Telegram, вызов
      отвечает `Rate limit exceeded (FloodGate) ... waiting N seconds ...`.
- [ ] При свежем голосовом, где Telegram присылает итоговое обновление → ровно 1
      `TranscribeAudioRequest`, текст из обновления.
- [ ] При потерянном обновлении → через ~30 с ровно один запасной запрос; готов → текст,
      нет → `pending`.
- [ ] При отказе по слоту во время чтения истории в режиме `auto` → история возвращается,
      расшифровки помечены `transcript pending`, дальнейшие голосовые не расшифровываются.
- [ ] При движке `groq` → слоты `transcribe` не тратятся.
- [ ] Ни на одном пути промежуточный текст не сохраняется как готовый и обработчик
      обновлений не остаётся на клиенте.
- [ ] Полный прогон апстрима: падают только 15 известных тестов `tests/test_event_streams.py`.
- [ ] Ветка `feat/transcribe-floodgate` в форке; описание PR — в этом файле; PR не открыт.

## Как проверить

```bash
uv run --locked pytest tests/test_transcription.py tests/test_voice_transcripts.py \
  tests/test_transcript_cache_readonly.py tests/test_floodgate_gate.py \
  tests/test_floodgate_breaker.py tests/test_view_video.py -q
uv run --locked pytest -q          # один раз, в чате 3
uv run --locked black --check <изменённые файлы>
uv run --locked flake8 --select=E9,F63,F7,F82,F401,F841 <изменённые файлы>
git log --oneline upstream/main..feat/transcribe-floodgate
```

## Отступления

Менять значения категории, место её объявления, контракт ответа при отказе или схему ожидания
(Р-2…Р-4), источник дедлайна и способ обрезки prefetch (Р-8), способ учёта посылок и
отказ от сна на флуде (Р-9) — только с обоснованием и вопросом владельцу через оркестратора. Детали реализации
(имена хелперов, структура буфера, разбиение коммитов внутри чата) — на усмотрение исполнителя.

## Открытые вопросы

- ~~Общий бюджет времени `prefetch_transcripts`~~ — автор апстрима попросил его в этом PR:
  Р-8, чат 4.
- Если автор апстрима попросит убрать события — второй коммит заменяется редким опросом из
  бюджета (Р-1); решение через оркестратора.
- ~~**К владельцу до чата 5 (Р-9).** Учёт каждой посылки идёт через приватные части Telethon
  (`_call`, `_sender`, `_flood_waited_requests`) — тот же приём, что уже в апстриме у
  `_PartClient`. Публичный путь (порог флуда 0 под замком, как `resolve_phone`) не закрывает
  повторы на серверных ошибках, то есть не выполняет просьбу автора целиком. И побочное
  изменение: `transcribe_voice` больше не спит на FloodWait ≤ 60 с, а сразу отвечает «подождите
  N секунд». Составитель выбрал приватный путь; если владелец против — чат 5 по варианту А
  (Р-9) с явной оговоркой в ответе автору.~~ — владелец 17.12.2026 выбрал приватный путь
  (вариант Б): учитывать каждую посылку.

## Доработка по ревью автора (чаты 4–6)

PR #640 открыт, автор апстрима поставил CHANGES_REQUESTED (16.12.2026):

> Please bound automatic transcription prefetch by the tool time budget so message history can
> still return, and account for or constrain Telethon retries so each underlying transcription
> request respects the rate limit. Could you please add coverage for both cases?

Решения — [`01-decisions.md`](01-decisions.md), Р-8…Р-12 (Р-5 пересмотрен в Р-9).

### Где работать

- Тот же worktree и ветка `feat/transcribe-floodgate` (путь даст оркестратор), вершина
  `b693b1d`, 4 коммита поверх `7800be1`. Ветка уже в форке и в открытом PR: до чата 6 **не
  пушить**. Новые коммиты — поверх, существующие не переписывать (Р-11).
- Перед началом каждого чата: `git -C <worktree> status` чистый, `git log --oneline -6`
  совпадает с ожидаемым (после чата 4 — плюс его коммиты).
- Остальное — как в «Где работать» выше (uv, английский в коммитах, трейлер).

### Инварианты доработки

- Без дедлайна инструмента (прямой вызов, тесты, `TELEGRAM_TOOL_TIMEOUT_SECONDS <= 0`)
  prefetch ведёт себя как сейчас.
- Обрезка prefetch по времени не роняет чтение, не пишет в кэш, не оставляет обработчиков
  обновлений, записей `_INFLIGHT_LOCKS` и задач.
- Внешняя отмена (таймаут инструмента, отмена клиентом) не проглатывается prefetch'ем.
- Каждая реальная посылка `TranscribeAudioRequest`, включая повторы Telethon на серверных
  ошибках и после миграции, берёт слот `transcribe` непосредственно перед отправкой; нет слота
  — посылки нет.
- Ни `flood_sleep_threshold`, ни `request_retries` клиента не меняются; FloodWait на
  расшифровке не просыпается, а возвращается штатным ответом; кэш флудов Telethon
  (`_flood_waited_requests`) заполняется так же, как сделал бы Telethon.
- Все прежние инварианты фазы (выше) остаются; существующие тесты — зелёные (меняются только
  фейки клиента, не ожидания).

### Ловушки доработки

- `TimeoutError` — подкласс `Exception`: в prefetch его ловить до `except Exception: continue`.
- `asyncio.timeout_at` берёт время `loop.time()`, не `time.time()`/`monotonic()` — дедлайн в
  ContextVar хранить в тех же единицах.
- ContextVar сбрасывать токеном (`var.reset(token)`) в `finally` `annotated_handler`, а не
  ставить `None`: вложенные/параллельные вызовы в одном контексте не должны затирать друг друга.
- `annotated_handler` для `send_local_document` подменяет таймаут на 1800 с — дедлайн ставить
  из итогового `timeout`, а не из `_tool_timeout_seconds()`.
- `_call` Telethon ловит `FloodWaitError` и спит **до** того, как исключение дойдёт до нас:
  перехватывать надо внутри `send`, а наружу из `send` поднимать исключение, которого нет в
  списках `except` `_call` (`client/users.py`).
- `TelegramRateLimitedError` из `send` `_call` не ловит — это и нужно; но в
  `_transcribe_via_telegram` первое `except Exception` проверяет `is_premium_rpc_error` —
  отказ гейта ловить раньше и отдавать прежний словарь отказа (без `str(e)`: в нём метка
  аккаунта).
- Кэшированный флуд (`_flood_waited_requests`) поднимается `_call` **до** `send` — значит, без
  слота; отличать по флагу `dispatched` и превращать в `runtime._CachedFloodWait`, как
  `_PartClient`.
- `e.seconds == 0` (бывает на тестовых серверах) Telethon поднимает до 1 — при записи в кэш
  флудов повторить.
- Офлайн-клиент `TelegramClient(MemorySession(), ...)`: `get_input_entity` с уже готовым
  `InputPeer*` в сеть не ходит; `account_is_premium` в тестах подменять, как в существующих
  тестах; `asyncio.sleep` патчить — иначе повтор на `ServerError` реально спит 2 с.
- Фейки клиента в трёх файлах тестов не знают `_call`/`_sender` — дописать фейкам (Р-10).
- Тест через `request_handlers[CallToolRequest]` идёт через `with_account`, FloodGate и
  аннотации — смотреть образец `tests/test_get_participants.py`, а не собирать запрос с нуля.

### Чат 4 — бюджет времени auto-prefetch (Р-8)

- [ ] `runtime.py`: ContextVar дедлайна вызова и хелпер остатка (Р-8 п. 1); `annotated_handler`
      ставит дедлайн из итогового `timeout` перед `wait_for`, сбрасывает токеном в `finally`;
      без предела — не ставит.
- [ ] `transcription.py::prefetch_transcripts`: запас `_PREFETCH_TOOL_MARGIN_SECONDS = 5.0` с
      комментарием; срок = дедлайн − запас; перед каждым голосовым срок вышел → `return`;
      `transcribe_cached` под `asyncio.timeout_at(срок)`; `TimeoutError` → `return` (до
      `except Exception`). Без дедлайна — прежний код пути. Docstring.
- [ ] `.env.example`: строка про `auto` — «…and by the tool timeout
      (TELEGRAM_TOOL_TIMEOUT_SECONDS)».
- [ ] Тесты Р-10, блок Р-8 (все пункты).
- [ ] Прогон: файлы из «Как проверить» + `tests/test_get_participants.py` (если трогали общий
      обработчик — убедиться, что его тест цел); black, flake8 на изменённых файлах.
- [ ] Коммит, например `feat(transcription): bound auto prefetch by the tool time budget`.
- [ ] Код-ревью по Р-12: агент на Opus, путь worktree, полные SHA,
      `/code-review xhigh <первый>^..<последний> --max-findings 9`. Принятое — отдельным
      коммитом; отклонённое — И-3 в `01-decisions.md`.
- [ ] «Итог чата 4» в «Итог реализации» (коротко: что сделано, SHA, отступления, что передаётся
      чату 5). Ветку не пушить.

**Критерии приёмки чата 4.**
- [ ] При дедлайне и висящей расшифровке → `get_history`/`list_messages` возвращает историю до
      дедлайна, голосовые `transcript pending`, обработчиков нет, кэш пуст.
- [ ] При двух голосовых, где второе не успевает → первое в кэше, второе pending, третье не
      тронуто.
- [ ] Без дедлайна → все прежние тесты зелёные без правок ожиданий.
- [ ] Инструмент через MCP-обработчик видит дедлайн ≈ таймаута; при таймауте `0` — нет
      дедлайна; после вызова значение сброшено.

### Чат 5 — слот на каждую посылку Telethon, FloodWait без сна (Р-9)

- [ ] `transcription.py`: хелпер посылки через `cl._call(<обёртка с send>, request,
      flood_sleep_threshold=0)` по Р-9 п. 1–3; оба `TranscribeAudioRequest` идут через него;
      отдельный слот перед `add_event_handler` убрать (Р-9 п. 5); `_transcribe_slot_refusal`
      переиспользовать или свернуть — на усмотрение, но ответ на отказ прежний (Р-9 п. 4).
- [ ] FloodWait: перехват в `send`, запись в `cl._flood_waited_requests`, исходное исключение
      наружу; без посылки → `runtime._CachedFloodWait`.
- [ ] `prefetch_transcripts`: остановка и на `runtime.FLOOD_WAIT_ERRORS` (Р-9 п. 6).
- [ ] Docstring `_transcribe_via_telegram` и модульный — одна фраза: каждая посылка, включая
      повторы Telethon, берёт слот; флуд не просыпается. Комментарий у хелпера — почему через
      `_call` (ссылка на `_PartClient` как на тот же приём).
- [ ] Фейки клиента (`tests/test_transcription.py`, `tests/test_voice_transcripts.py`,
      `tests/test_view_video.py`): минимальные `_sender`/`_call` (Р-10).
- [ ] Тесты Р-10, блок Р-9 (все пункты), на настоящем офлайн `TelegramClient`.
- [ ] Прогон файлов из «Как проверить» + `tests/test_media_stream.py` (общий приём `_call`) и
      `tests/test_floodgate_*`; black, flake8.
- [ ] Коммит, например `fix(transcription): meter every Telethon send of transcribeAudio`.
- [ ] Код-ревью по Р-12, `--max-findings 10`; находки — И-4 в `01-decisions.md`.
- [ ] «Итог чата 5». Ветку не пушить.

**Критерии приёмки чата 5.**
- [ ] При `ServerError` и повторе Telethon → 2 посылки и 2 слота; без слота на повтор → 1
      посылка и ответ FloodGate.
- [ ] При `FloodWaitError` ≤ порога клиента → сна нет, ответ FloodWait сразу, кэш флудов
      Telethon записан; следующий вызов отбивается локально без посылки и без слота.
- [ ] Порог клиента и `request_retries` после любых путей прежние.
- [ ] prefetch на флуде останавливается, история возвращается.
- [ ] Не больше 2 слотов на сообщение без сбоев; все прежние тесты зелёные.

### Чат 6 — перебазирование, полный прогон, пуш, текст PR и черновик ответа

- [ ] `git fetch upstream && git rebase upstream/main` (ожидается `36a598f` или новее; два
      известных коммита трогают только `export_contacts` — конфликтов не ждём). Конфликт —
      разрешить, прогнать файлы из «Как проверить».
- [ ] Полный прогон **один раз**: `uv run --locked pytest -q`. Ожидаемо 15 падений в
      `tests/test_event_streams.py` — сверить, что это **те же** 15, что на чистом
      `upstream/main` (при сомнении — прогнать этот файл на чистом `upstream/main` в отдельном
      временном worktree и сравнить имена). Другое падение: наше — чинить (коммит + ревью
      `--max-findings 6`), чужое — записать.
- [ ] black и flake8 (`--select=E9,F63,F7,F82,F401,F841`) на всех изменённых веткой файлах
      (`git diff --name-only upstream/main...HEAD -- '*.py'`).
- [ ] `git push --force-with-lease origin feat/transcribe-floodgate` (после rebase история
      переписана). Больше ничего в GitHub: **не комментировать PR, не менять описание, не
      запрашивать ревью** — это делает оркестратор после «ок» владельца.
- [ ] Обновить раздел «Описание PR» ниже:
  - «Not covered»: убрать пункты про внутренние повторы Telethon и общий бюджет времени
    prefetch; пункт «An actual FLOOD_WAIT from Telegram is not fed back into the gate» уточнить
    (теперь кэш Telethon заполняется, prefetch останавливается; в гейт из prefetch по-прежнему
    не передаётся);
  - «What»/«Behaviour»: дедлайн инструмента и обрезка prefetch (что остаётся pending, что
    ничего не висит, без дедлайна — как раньше); слот на каждую посылку Telethon через `_call`
    (как `_PartClient`), FloodWait не просыпается, кэш Telethon заполняется, кэшированный флуд —
    `_CachedFloodWait`; изменение: `transcribe_voice` больше не спит на флуде ≤ 60 с;
  - «Tests»: новые случаи и свежие цифры прогона (шесть файлов + полный: «N passed, 15 failed —
    the 15 are all in `tests/test_event_streams.py` and fail the same way on a clean `main`»);
  - без личных путей и ссылок на наш проект; концовка `🤖 Generated with [Claude
    Code](https://claude.com/claude-code)`.
- [ ] Черновик ответа автору (английский) — в подраздел «Ответ автору (черновик)» в конце
      «Описания PR»: коротко, по пунктам ревью — что сделано для каждого, где тесты, одна
      строка про изменение поведения на флуде и почему `_call` (тот же приём, что
      `_PartClient`); вопрос, если остаётся. Без «Generated with» в ответе, если оркестратор не
      скажет иначе.
- [ ] «Итог чата 6»: SHA новой вершины, база, цифры прогона, что изменено в описании. Строка
      статуса в `PLAN.md` — «фаза 01 — доработка по ревью запушена, описание и ответ ждут ок
      владельца». Закоммитить эти файлы плана в `main` проекта и запушить (правка только `.md`
      — прямой коммит разрешён).

**Критерии приёмки чата 6.**
- [ ] Ветка перебазирована на свежий `upstream/main` и запушена в форк с `--force-with-lease`.
- [ ] Полный прогон: падают только 15 известных тестов `tests/test_event_streams.py`.
- [ ] Раздел «Описание PR» обновлён, черновик ответа автору есть; в GitHub ничего не
      опубликовано.

## Описание PR

Title: `feat(transcription): pace native transcription with FloodGate and wait for updateTranscribedAudio`

## What

- A new FloodGate category `transcribe` (9 requests per 32 s per account). Every `messages.transcribeAudio` request made by the `telegram` engine takes one slot right before it is sent. No slot means the request is not sent, and the reply is the usual FloodGate one (`Rate limit exceeded (FloodGate) ... waiting N seconds ... Do NOT retry immediately`).
- The 2-second polling loop (up to 11 requests per message) is replaced by waiting for `updateTranscribedAudio`. A temporary `events.Raw(types=UpdateTranscribedAudio)` handler is installed on the client before the request and removed in `finally`. It collects final updates by `transcription_id`. If the first reply is `pending`, the call waits up to 30 s for the final update. If none arrives, it sends one fallback request. That makes at most 2 requests and 2 slots per message.
- `prefetch_transcripts` (`TELEGRAM_TRANSCRIBE=auto`) stops after the first refusal by the gate or the first FloodWait, so reading history goes on and the messages stay `transcript pending`.
- Review follow-up. (1) The tool call's deadline (`TELEGRAM_TOOL_TIMEOUT_SECONDS`) is now kept in a `ContextVar` set by `annotated_handler` (`runtime.tool_time_left()`); `prefetch_transcripts` stops at that deadline minus a 5 s margin for the rest of the tool. (2) Every actual send of `TranscribeAudioRequest` goes through the client's `_call` with our own sender, as `_PartClient` does, so Telethon's internal repeats (server errors, DC migration) take a `transcribe` slot each too.

## Why

**What happened.** One call that transcribed 26 voice messages of one chat on a Premium account, with the client re-requesting each message while it was `pending`, ended in `FLOOD_WAIT` of 2582 s (about 43 minutes). It was not the weekly free quota: the account is Premium. So we measured the limit before changing anything.

**How we measured** (Premium account, one log line per request; from the second step on, Telethon with `flood_sleep_threshold=0` so that no flood wait was slept through silently):

- *Pacing without a flood.* The same 26 messages, one request each, in batches of at most 8 with 30-60 s pauses: 26 requests in about 4 minutes, no FloodWait.
- *Finding the boundary.* 26 requests back to back: 10 succeeded, the 11th got `FLOOD_WAIT_30`. At ~1.5 requests/s: 10 succeeded, the 11th got `FLOOD_WAIT_24`. Batches of 10 / 10 / 6 with 35 s pauses: all 26 succeeded. In every flood, the request time plus X was the start of the window plus ~31 s. So the limit is a request count, not a rate: at most 10 `messages.transcribeAudio` per ~31 s per account. Already transcribed (cached) messages count the same as fresh ones, and the recording length does not matter.
- *Fresh recordings.* 10 requests in a row, the 11th got `FLOOD_WAIT_26` (same window). One message polled every 2 s needed 4 requests before it was ready (~7 s). Then 28 different fresh messages (5-219 s long) with a budget of 9 requests per 32 s and no polling, waiting for `updateTranscribedAudio` instead: 28 requests in 65 s, no FloodWait; 27 final updates arrived, one never did, and a single repeated request for that message returned the finished text at once.
- *Long recordings.* Final text after 42.4 s for a 9:10 recording and 93.0 s for a 9:34 one, with partial `pending=True` updates on the way.

**Why polling hurts.** The current loop sends up to 11 requests for one message that stays `pending`, so a couple of long recordings use up the whole window, and every following request of the account hits a real FloodWait. Telegram also sends `updateTranscribedAudio` with the same `transcription_id` once the text is ready ([messages.transcribeAudio](https://core.telegram.org/method/messages.transcribeAudio), [transcribe API](https://core.telegram.org/api/transcribe)), so polling is not needed at all.

**Why these numbers.**

- *9 per 32 s* keeps one request and about one second of margin below the measured boundary (10 per ~31 s), and it is the budget the 28-message run used without a flood.
- *30 s wait.* Short messages were ready in 5-7 s, 3-4 minute ones in 18-22 s, and all 27 updates that arrived came within 22.4 s. 30 s covers the usual case with a margin and still leaves room within the 55 s tool timeout for one fallback request. Recordings of 9-12 minutes take 40-95 s: they come back `pending`, and a later call gets the finished text with its first request, because Telegram keeps the transcription.
- *One fallback request.* An update can be lost (1 of 28 in the run). One repeated request recovers it and keeps the cost at most 2 requests per message.

**Where.** The category is declared in `runtime._floodgate()` next to `resolve_guard`, so the vendored `rate_limit_gate.py` is untouched. `transcribe_voice` stays in the `default` tool category: the groq/openai/whisper engines never call this method and must not spend its slots.

## Behaviour

- Only the `telegram` engine spends `transcribe` slots, and only right before a `TranscribeAudioRequest`, after the Premium check and `get_input_entity`. Other engines spend none.
- A refusal is returned through the existing error contract (`{"status": "error", "exception": TelegramRateLimitedError}`), so `transcribe_voice` and `view_video` need no changes. Refusals and errors are never cached.
- No account label (a call outside `with_account`) means no slot and no log line, the same as `_check_resolve_floodgate`. `TELEGRAM_FLOODGATE=0` takes no slots.
- The update handler ignores updates for other `transcription_id`s, so parallel calls on one client each get their own text. Intermediate updates (`pending=True`, growing text) are never taken as the final text. An update that arrives before the reply to the request, or while the fallback request is in flight, is not lost. The handler is removed on errors, refusals and task cancellation (the tool timeout).
- Very long recordings (9-12 minutes) take 40-95 s to transcribe. They return `pending`, and a repeated call later gets the finished text with its first request (Telegram keeps the transcription).
- The `transcribe_voice` docstring no longer says it polls.
- Responses and logs carry no chat or message ids and no exception text, as before.
- Time budget: with a tool timeout, `prefetch_transcripts` starts no recording once the time left minus 5 s is spent and cancels the one in progress at that moment; what is not done stays `transcript pending`, nothing is cached for it, and the update handler and the in-flight lock are released. The history itself is still returned. An outer timeout or cancel is not swallowed. Without a deadline (direct call, `TELEGRAM_TOOL_TIMEOUT_SECONDS <= 0`) nothing changes.
- Retries: each send by Telethon (the first one, a repeat after a server error or after a DC migration) takes one `transcribe` slot right before it goes out; no slot, no send. `flood_sleep_threshold` and `request_retries` of the client are not changed.
- FloodWait: `_call` is given `flood_sleep_threshold=0` for this request, so a `FLOOD_WAIT_X` is no longer slept through (`transcribe_voice` used to sleep on a flood of up to 60 s). It comes back as the usual FloodWait reply, the flood is written to Telethon's `_flood_waited_requests` the way Telethon would, and a later call for the same request is answered from that cache without a send or a slot (`runtime._CachedFloodWait`, as in `_PartClient`). A repeat after a server error first checks that cache, so it does not go out in the middle of a flood recorded by a parallel call. Prefetch stops on a flood.
- Short floods that Telethon used to sleep through silently are now seen by the circuit breaker, like those of `_PartClient`; FloodWait and `_CachedFloodWait` of transcription count towards it as for the other tools.

## Not covered

- Telethon's own internal retries are not counted. `_call` sleeps and repeats on `FLOOD_WAIT_X` when X is within `flood_sleep_threshold`, and repeats on server errors up to `request_retries` times. The gate sees one call, so one slot. The repeat after a flood wait goes out after the window Telegram named itself, and the 9/32 budget keeps this process from reaching it, so counting each internal send was not worth a custom client wrapper.
- There is no shared time budget for `prefetch_transcripts`. In `auto` mode it handles up to 5 voice messages one after another, and with a lost update each can wait up to 30 s, which can exceed `TELEGRAM_TOOL_TIMEOUT_SECONDS` (55 s). It was already possible with the old polling (up to ~20 s per message), and the usual case is faster than polling now. A shared budget would be a separate change.
- An actual `FLOOD_WAIT` from Telegram is not fed back into the gate.
- `FloodGate` limits for other engines or for `get_me`/`get_input_entity` are unchanged.

## Tests

- New and rewritten cases in `tests/test_transcription.py` and `tests/test_voice_transcripts.py` (offline, fake client that records handlers): the category is registered with 9/32; the 10th request in the window is refused and nothing is sent, and it passes again after the window; categories are independent in both directions; a refusal on the fallback request; `transcribe_voice` answers with the FloodGate text, without ids and with exactly one log line; no label means no slot and no "budget check failed"; `TELEGRAM_FLOODGATE=0`; the groq engine spends no slots; ready on the first reply (1 request); `pending` then the final update (1 request); an update before the reply and during the fallback request; intermediate and foreign updates ignored; a second `pending` with a new id; no update then a ready fallback (2 requests) or `pending` (2 requests, nothing cached); `FloodWaitError` on the fallback; the handler removed after errors, refusals and cancellation; two parallel calls on one client; `auto` prefetch caches text from the update and stops after a refusal.
- Review follow-up cases: prefetch stops at the tool deadline and leaves the rest pending; what finished before it is kept and the next one is not touched; nothing starts when the deadline has passed or less than the margin is left; no deadline means no bound; an outer timeout or cancel is not swallowed; an engine's own `TimeoutError` is an ordinary error; the update handler is released at the deadline; `list_messages`/`get_history` still return the history; the MCP handler sets the deadline from the tool timeout, none at `0`, and resets it after the call (also after a timeout). With a real offline `TelegramClient` and its real `_call`: a repeat after `ServerError` is two sends and two slots; no slot for the repeat means one send and the FloodGate reply; no account label means no slots; `FloodWait` of 30 s with a 60 s threshold is not slept, fills Telethon's cache, and the next call is `_CachedFloodWait` without a send or slot; `FLOOD_WAIT_0` is stored as 1 s; the threshold and `request_retries` are untouched; at most 2 slots without failures; a flood recorded between two sends; a repeat after a DC migration. The deadline tests do not use real time (the fake engine moves the event loop clock), so they do not depend on machine speed.
- The transcription/FloodGate/video test files plus `test_get_participants.py`: 348 passed.
- `black` and `flake8` (`--select=E9,F63,F7,F82,F401,F841`) pass on the changed files.
- Full suite: 3208 passed on the rebased branch. `tests/test_event_streams.py` (stdio subprocess tests) is flaky in this environment: it failed 2-5 tests per run both on our branch and on a clean `main` checkout, with the same kind of failures, and passed completely in one full run, so it is unrelated to this change. The 15 are all in `tests/test_event_streams.py` and fail the same way on a clean `main` checkout in the same environment, so they are unrelated to this change.

🤖 Generated with [Claude Code](https://claude.com/claude-code)

### Ответ автору (черновик)

Не опубликован: ждёт «ок» владельца. Без «Generated with».

```
Thanks for the review. Both points are addressed; the branch is rebased on the current main (36a598f).

1. Prefetch bounded by the tool time budget. `annotated_handler` now keeps the call's deadline in a ContextVar (`runtime.tool_time_left()`, reset with the token in `finally`; no deadline when `TELEGRAM_TOOL_TIMEOUT_SECONDS <= 0`). `prefetch_transcripts` stops at that deadline minus a 5 s margin: it starts nothing new, cancels the recording in progress, and leaves the rest as `transcript pending`, so `list_messages`/`get_history` still return the history. The handler and in-flight lock are released, nothing is cached, and an outer timeout or cancel still propagates. Tests: `tests/test_transcription.py` (prefetch cases) and `tests/test_voice_transcripts.py` (history still returned, handler sets and resets the deadline).

2. Telethon retries now respect the rate limit. Every actual send of `TranscribeAudioRequest` goes through the client's `_call` with our own sender (the same approach as `_PartClient`), and takes a `transcribe` slot right before the send; a repeat after a server error or DC migration takes its own slot, and no slot means no send. Tests use a real offline `TelegramClient` and its real `_call`: repeat after `ServerError` = 2 sends and 2 slots, refused repeat = 1 send, repeat after migration, no more than 2 slots without failures.

One behaviour change: `transcribe_voice` no longer sleeps through a FloodWait of up to 60 s. It is returned as the usual FloodWait reply, Telethon's flood cache is filled as Telethon would, and the next call is answered from it without a send or a slot. Short floods that were slept silently are now also seen by the circuit breaker, like those of `_PartClient`. If you would rather not count a cached transcription flood towards the breaker, that is an easy change.

Also made the deadline tests independent of machine speed (the fake engine moves the loop clock instead of relying on a real 1 s deadline). The full suite passes except for `tests/test_event_streams.py`, which is flaky the same way on a clean main.
```

## Итог реализации

### Итог чата 1

- **База:** `upstream/main` = `7800be1` (v3.5.32). Worktree отдельный, ветка
  `feat/transcribe-floodgate`, не запушена.
- **Сделано:** категория `transcribe` 9/32 с (константа `TRANSCRIBE_FLOODGATE_CATEGORY` в
  `runtime.py`, комментарий-источник); слот перед каждым `TranscribeAudioRequest` (первым и
  каждым повтором опроса) через `_transcribe_slot_refusal()`; нет метки аккаунта — слот не
  берётся; отказ — `{"status": "error", ..., "exception": TelegramRateLimitedError}`;
  `prefetch_transcripts` останавливается на первом отказе. Тесты — в `tests/test_transcription.py`
  и `tests/test_voice_transcripts.py` (в т.ч. ответ `transcribe_voice` и листинг в `auto`).
  Прогон шести файлов из плана — 270 passed (после правки теста — файл 114 passed); black и
  flake8 чисто.
- **Отступления от плана:** нет. Заметка: `try_floodgate_budget_admission` при успехе
  возвращает `0.0`, а не `None`, поэтому в тестах проверка `not wait`.
- **Ревью:** см. `01-decisions.md`, И-1.
- **Передаётся в чат 2:** (1) докстринг `transcribe_voice` в `tools/messages.py` («polls
  briefly, up to ~20s») и модульный докстринг — поправить; (2) проверить, что новая схема даёт
  не больше 2 слотов на сообщение; (3) готовые хелперы тестов: фикстура `account_label`,
  `_FakeTelegramClient` в `tests/test_transcription.py` ещё без `add_event_handler`;
  (4) тест `test_transcribe_voice_says_how_long_to_wait_when_the_floodgate_paces_it` берёт
  `account="acc"`, чтобы появилась метка; (5) `/code-review` из агента надо направлять на
  worktree явно.
- **Коммиты:** `6e62ca5` feat(transcription): pace native transcription with a floodgate
  category; `16881ae` test(transcription): check that busy categories do not block transcribe.

### Итог чата 2

- **Сделано:** `_transcribe_via_telegram` по схеме Р-4: слот, затем временный
  `events.Raw(types=UpdateTranscribedAudio)` (ставится до запроса, снимается в `finally`),
  итоговые обновления копятся по `transcription_id`, ожидание до `_UPDATE_WAIT_SECONDS = 30.0`,
  один запасной запрос; не более 2 слотов на сообщение. `_POLL_*` удалены, докстринги
  (модульный, функции, инструмент `transcribe_voice`) обновлены. Фейки тестов получили
  `add_event_handler`/`remove_event_handler` (+ выдача обновления до ответа и по таймеру);
  старые тесты опроса переписаны, добавлены тесты из плана и по находкам ревью.
  Шесть файлов плана + `test_view_video.py` — 216 passed (три затронутых файла); black и flake8
  чисто.
- **Отступления от плана:** слот берётся до установки обработчика (отказ не тратит
  `add_event_handler`); `tests/test_view_video.py` — в фикстуру клиента добавлены пустые методы
  обработчиков.
- **Ревью:** `01-decisions.md`, И-2.
- **Коммиты:** `dbed7c0` feat(transcription): wait for updateTranscribedAudio instead of
  polling; `b693b1d` fix(transcription): keep an update that arrives during the second request.
- **Передаётся в чат 3:** полный прогон один раз; в «Not covered» описания PR — внутренние
  повторы Telethon (Р-5), общий бюджет времени prefetch (в `auto` до 30 с на голосовое при
  потере обновления); ветка не запушена.

### Итог чата 3

- **Rebase:** `upstream/main` не ушёл вперёд (всё ещё `7800be1`, v3.5.32), ветка уже стоит на нём; конфликтов нет.
- **Полный прогон:** `uv run --locked pytest -q` — 3160 passed, 15 failed за 3 мин 53 с. Все 15 в
  `tests/test_event_streams.py`, набор тот же, что на чистом `main`; других падений нет, код не правился,
  ревью не требовалось. Шесть файлов плана: 287 passed. black и flake8 по 6 изменённым файлам чисто.
- **Пуш:** ветка `feat/transcribe-floodgate` в форке `agroznykh/telegram-mcp`, голова
  `b693b1df6a1c22a9eb5c5721c46967073dfe1614` (4 коммита поверх `7800be1`, 6 файлов, +736/-59). PR не открыт.
- **Описание PR:** раздел «Описание PR» выше.
- **Отступления:** нет.

### Итог чата 4

- **Сделано (Р-8):** `runtime.py` — `_TOOL_DEADLINE` (ContextVar, время `loop.time()`) и `tool_time_left()`;
  `annotated_handler` ставит дедлайн из итогового `timeout` перед `wait_for` и сбрасывает токеном в `finally`
  (без предела не ставит). `transcription.py` — `_PREFETCH_TOOL_MARGIN_SECONDS = 5.0`;
  `prefetch_transcripts`: срок = дедлайн − запас, перед каждым голосовым срок вышел → `return`,
  `transcribe_cached` под `asyncio.timeout_at(срок)`, `TimeoutError` → `return` только если
  `deadline.expired()` (иначе собственный таймаут движка — обычная ошибка, `continue`), до `except Exception`.
  `.env.example` и docstring обновлены. Без дедлайна путь прежний.
- **Тесты (Р-10, блок Р-8):** `tests/test_transcription.py` — 9 новых (обрезка и pending, первое готово/второе
  обрезано/третье не тронуто, срок уже вышел, запас 5 с, без дедлайна, внешний timeout с дедлайном и без,
  cancel до своего срока, `TimeoutError` движка, снятие обработчика Telegram на дедлайне);
  `tests/test_voice_transcripts.py` — `list_messages`/`get_history` возвращают историю с pending при
  дедлайне, 3 теста MCP-обработчика (остаток ≈ таймаута, при `0` — `None`, сброс после вызова и после
  `GEN-TIMEOUT`; временный инструмент через `runtime.mcp.add_tool`). Прогон шести файлов плана +
  `test_get_participants.py`: 336 passed (дважды подряд); black и flake8 чисто.
- **Коммиты:** `8b1222e9428eb037d363e5eebee6b997770c24ef` feat(transcription): bound auto prefetch by the tool
  time budget; далее два test-коммита (см. И-3), последний — вершина ветки. Не запушено.
- **Отступления:** нет. Фейки клиента править не пришлось (для чата 4 `_call` не нужен).
- **Ревью:** `01-decisions.md`, И-3.
- **Передаётся в чат 5:** вершина ветки — после трёх коммитов чата 4; тесты с реальным временем (0,5–1 с)
  чувствительны к нагрузке — в чате 5 для повторов не использовать реальное время; `tool_deadline` и
  `_hanging_after` в `tests/test_transcription.py` можно переиспользовать.

### Итог чата 5

- **Сделано (Р-9, вариант Б):** `transcription.py` — `_send_transcribe_request(cl, request)`: `cl._call(SimpleNamespace(send=...), request, flood_sleep_threshold=0)`; в `send` слот `transcribe` перед каждой реальной посылкой (нет метки — без слота), чтение `cl._sender` на каждой посылке; `FloodWaitError`/`FloodPremiumWaitError` из отправителя оборачиваются в приватное `_FloodWaited`, снаружи пишется `cl._flood_waited_requests` (0 с → 1 с) и поднимается исходное исключение; флуд без посылки → `runtime._CachedFloodWait`. Оба `TranscribeAudioRequest` идут через хелпер; слот до `add_event_handler` убран, `_transcribe_slot_refusal` заменён `_slot_refusal(error)` (тот же ответ). `prefetch_transcripts` останавливается и на `FLOOD_WAIT_ERRORS`. Докстринги обновлены.
- **Фейки:** `_FakeTelegramClient`, `_FakeClient` (база `_TranscribingClient` и др.), клиент в `test_view_video.py` получили `_sender`/`_call`/`_flood_waited_requests`; `_CountingClient` — `add/remove_event_handler` (слот теперь берётся после установки обработчика, Р-9 п. 5).
- **Тесты (Р-10, блок Р-9)** в `tests/test_voice_transcripts.py`, фикстура `wire` на настоящем офлайн `TelegramClient`: повтор на `ServerError` — 2 посылки и 2 слота; без слота на повтор — 1 посылка и ответ FloodGate (в т.ч. через `transcribe_voice`, кэш пуст); без метки — без слотов; `FloodWait` 30 с при пороге 60 — сна нет, кэш Telethon записан, следующий вызов — `_CachedFloodWait` без посылки и слота; `FLOOD_WAIT_0` → 1; порог и `request_retries` прежние; не больше 2 слотов без сбоев; `transcribe_voice` на флуде — штатный текст и одна строка лога; prefetch останавливается на флуде; + по ревью: флуд между повторами, повтор после миграции DC. Прогон (6 файлов плана + `test_media_stream`, `test_get_participants`, `test_floodgate_*`): 429 passed, 1 нестабильный тест чата 4 (см. И-4) на повторном прогоне зелёный; `test_transcription.py` целиком 140 passed. black, flake8 чисто.
- **Коммиты:** `0ea43576ad9c487a7018be4a8c572d8919df2a39` fix(transcription): meter every Telethon send of transcribeAudio; `5b0e5f1a23063b25568e2bef259eeb5276a8da7a` fix(transcription): stop a Telethon repeat when a flood was cached meanwhile (вершина). Не запушено.
- **Ревью:** `01-decisions.md`, И-4. Вопрос владельцу: засчитывать ли флуды транскрипции в автомат-выключатель (закрывает инструмент на 300 с после трёх) — оставлено как в Р-9.
- **Отступления:** нет. **Чату 6:** описание PR — упомянуть изменение «не спит на флуде» и сверку кэша перед повтором; нестабильный тест чата 4.

### Итог чата 6

- **Правка флейка (дополнение A):** причина подтверждена замером — первое обращение к SQLite-кэшу (`_connect`) на этой
  машине занимает 0,1–2,4 с, реальный дедлайн 1,0 с проходил до вызова движка (`calls == []`); продакшен-код верен.
  Тесты дедлайна переведены на сдвиг часов цикла из фейкового движка/клиента, внешний timeout — через `reschedule`
  из движка. 50 прогонов целевого теста — 50 passed; с искусственной задержкой `_connect` 2 с — зелёные. Ревью —
  И-5 (3 nit, серьёзных нет).
- **Rebase:** на `upstream/main` = `36a598f` (v3.5.33), конфликтов нет. Новая вершина
  `e780eb82b6d11145906b8d95e8907d8b3b66111e` (10 коммитов поверх базы; хеши переписаны). Запушено
  `--force-with-lease` в форк.
- **Прогон:** полный — 3208 passed, 0 failed (`test_event_streams.py` нестабилен в этой среде: 2–5 падений за
  прогон и на нашей ветке, и на чистом `upstream/main`, в одном полном прогоне — 0; не наш). Файлы плана +
  `test_get_participants.py` — 348 passed. black, flake8 по 6 изменённым файлам чисто.
- **Описание PR:** обновлены What/Behaviour/Not covered/Tests (дедлайн и обрезка prefetch, слот на каждую посылку
  через `_call`, FloodWait без сна, `_CachedFloodWait`, фраза про breaker — решение владельца оставить как в
  апстриме); добавлен «Ответ автору (черновик)» (с одной строкой про смягчение для breaker). В GitHub ничего,
  кроме пуша ветки, не публиковалось.

