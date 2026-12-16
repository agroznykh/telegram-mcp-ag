# Фаза 01: PR в апстрим — лимит на расшифровку во FloodGate

**Цель фазы.** В `chigwell/telegram-mcp` нативная расшифровка (`messages.transcribeAudio`)
идёт под своей категорией FloodGate (9 запросов за 32 с на аккаунт), каждый запрос берёт слот,
а готовый текст ждётся из `UpdateTranscribedAudio` вместо опроса каждые 2 с. Без этого
фаза 02 (наш сервер) не может брать слот общей категории, а апстрим сам упирается в FloodWait.

Решения с обоснованием — [`01-decisions.md`](01-decisions.md) (Р-1…Р-7). Общий план —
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
- Учёт внутренних повторов Telethon (Р-5).
- Общий бюджет времени авто-расшифровки при чтении: `prefetch_transcripts` до 5 голосовых
  последовательно и сейчас может превысить таймаут инструмента (55 с) — это было и до нас
  (до 20 с опроса на сообщение), в PR не чиним. См. «Открытые вопросы».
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
      `## What`, `## Why`, `## Behaviour`, `## Not covered`, `## Tests`; цифры прогона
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
(Р-2…Р-4) — только с обоснованием и вопросом владельцу через оркестратора. Детали реализации
(имена хелперов, структура буфера, разбиение коммитов внутри чата) — на усмотрение исполнителя.

## Открытые вопросы

- Общий бюджет времени `prefetch_transcripts` (до 5 голосовых подряд против таймаута
  инструмента 55 с) — существовал и до нас; нужен ли отдельный PR — решает владелец после
  этой фазы.
- Если автор апстрима попросит убрать события — второй коммит заменяется редким опросом из
  бюджета (Р-1); решение через оркестратора.

## Описание PR

Title: `feat(transcription): pace native transcription with FloodGate and wait for updateTranscribedAudio`

## What

- A new FloodGate category `transcribe` (9 requests per 32 s per account). Every `messages.transcribeAudio` request made by the `telegram` engine takes one slot right before it is sent. No slot means the request is not sent, and the reply is the usual FloodGate one (`Rate limit exceeded (FloodGate) ... waiting N seconds ... Do NOT retry immediately`).
- The 2-second polling loop (up to 11 requests per message) is replaced by waiting for `updateTranscribedAudio`. A temporary `events.Raw(types=UpdateTranscribedAudio)` handler is installed on the client before the request and removed in `finally`. It collects final updates by `transcription_id`. If the first reply is `pending`, the call waits up to 30 s for the final update. If none arrives, it sends one fallback request. That makes at most 2 requests and 2 slots per message.
- `prefetch_transcripts` (`TELEGRAM_TRANSCRIBE=auto`) stops after the first refusal by the gate, so reading history goes on and the messages stay `transcript pending`.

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

## Not covered

- Telethon's own internal retries are not counted. `_call` sleeps and repeats on `FLOOD_WAIT_X` when X is within `flood_sleep_threshold`, and repeats on server errors up to `request_retries` times. The gate sees one call, so one slot. The repeat after a flood wait goes out after the window Telegram named itself, and the 9/32 budget keeps this process from reaching it, so counting each internal send was not worth a custom client wrapper.
- There is no shared time budget for `prefetch_transcripts`. In `auto` mode it handles up to 5 voice messages one after another, and with a lost update each can wait up to 30 s, which can exceed `TELEGRAM_TOOL_TIMEOUT_SECONDS` (55 s). It was already possible with the old polling (up to ~20 s per message), and the usual case is faster than polling now. A shared budget would be a separate change.
- An actual `FLOOD_WAIT` from Telegram is not fed back into the gate.
- `FloodGate` limits for other engines or for `get_me`/`get_input_entity` are unchanged.

## Tests

- New and rewritten cases in `tests/test_transcription.py` and `tests/test_voice_transcripts.py` (offline, fake client that records handlers): the category is registered with 9/32; the 10th request in the window is refused and nothing is sent, and it passes again after the window; categories are independent in both directions; a refusal on the fallback request; `transcribe_voice` answers with the FloodGate text, without ids and with exactly one log line; no label means no slot and no "budget check failed"; `TELEGRAM_FLOODGATE=0`; the groq engine spends no slots; ready on the first reply (1 request); `pending` then the final update (1 request); an update before the reply and during the fallback request; intermediate and foreign updates ignored; a second `pending` with a new id; no update then a ready fallback (2 requests) or `pending` (2 requests, nothing cached); `FloodWaitError` on the fallback; the handler removed after errors, refusals and cancellation; two parallel calls on one client; `auto` prefetch caches text from the update and stops after a refusal.
- The six transcription/FloodGate/video test files: 287 passed.
- `black` and `flake8` (`--select=E9,F63,F7,F82,F401,F841`) pass on the changed files.
- Full suite: 3160 passed, 15 failed. The 15 are all in `tests/test_event_streams.py` and fail the same way on a clean `main` checkout in the same environment, so they are unrelated to this change.

🤖 Generated with [Claude Code](https://claude.com/claude-code)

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
