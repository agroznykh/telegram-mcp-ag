# Фаза 02: наш сервер и скилл — расшифровка под лимитом Telegram

**Цель фазы.** `transcribe_voice_messages` отправляет каждый запрос к Telegram через проверенную
в апстриме функцию со слотом FloodGate, ждёт готовый текст событием вместо опроса, на FloodWait,
нехватке слота или конце времени отдаёт всё готовое и точный остаток, не режет длинные тексты, не
выдаёт частичный текст за готовый и объясняет отказы Telegram по-русски. Скилл учит ассистента
этому поведению. Без этого пачка голосовых упирается в FloodWait и теряет готовые расшифровки.

Решения с обоснованием — [`02-decisions.md`](02-decisions.md) (Р-1…Р-17). Общий план —
[`PLAN.md`](PLAN.md), фаза 02. Итог фазы 01 — там же, раздел «Итоги фаз».

## Указания владельца (17–18.12.2026)

1. Первый шаг фазы — разбор разницы между нашим `transcribe_voice_messages` и `transcribe_voice`
   апстрима с его авторасшифровкой (`TELEGRAM_TRANSCRIBE=auto`), и решение, что где оставить.
   Рассчитывали, что наш инструмент использует апстримовский запрос к Telegram (ожидание
   `UpdateTranscribedAudio`, слоты FloodGate, повторы — всё из фазы 01), а не держит свою копию.
   Учесть инвариант 3 (точка интеграции — `runtime.py`). Сохранить у нас: квоту бесплатного
   аккаунта, пачки до 50 id, аудиофайлы и подкасты, понятные сообщения. Решить, сохранять ли
   принудительное `TELEGRAM_TRANSCRIBE=off` и скрытие `transcribe_voice`.
   → **Разбор сделан составителем: `02-decisions.md`, Р-1…Р-3.** Итог: запрос отправляет функция
   апстрима `_send_transcribe_request` (слот на каждую посылку, FloodWait без сна); ожидание,
   раунды, квота, остаток и тексты — у нас; расшифровка апстрима остаётся выключенной и скрытой.
2. Автомат-выключатель (circuit breaker) FloodGate — оставить как в апстриме.
3. Проверка нативной расшифровки 17.12.2026: 12 записей 5–99 с — все финальные тексты кончаются
   законченной мыслью, обрезки нет; запись 39 с сначала вернула `pending` с частичным текстом
   (~47 слов), итог — ~95 слов. Гипотеза: «потерянный хвост» из коммита апстрима `83332e0` — это
   частичный текст `pending`, принятый за итог. Ограничения: записей длиннее 99 с не было,
   проверка по тексту, не по аудио. **Значит: никогда не выдавать `pending`-текст как готовый без
   пометки** (Р-8).
4. Пункты фазы 02 из `PLAN.md` — уточнены по итогам разбора (ниже, «Что входит»).
5. Код — только через PR в `main`; слияние и тег — только после «ок» владельца. Для слияния нужны
   проверки `tests-passed` и `install`.
6. Проект публичный: в файлах плана и в коде — никаких личных путей и инфраструктуры.

## Открытые вопросы владельцу

Ответ не блокирует старт: исполнитель делает по рекомендации, если владелец не сказал иначе.
**Оба вопроса решены владельцем 19.12.2026.**

1. **Решено владельцем 19.12.2026: по рекомендации — `download_story` включается только вручную, как `download_media`.** **`download_story` из нового апстрима** пишет файл на диск, как `download_media`. В `read-only`
   его нет (он не помечен «только чтение»). Рекомендация: считать его таким же инструментом «по
   включению вручную» — добавить в `config.FILE_TOOLS` (папки настраиваются, когда его включили) и
   дописать его в инвариант 1 `CLAUDE.md` рядом с `download_media`/`export_chat_history`
   (чат 1). Альтернатива — скрыть его во всех режимах, как `open_photo`.
2. **Решено владельцем 19.12.2026: живая проверка в чате 4 разрешена.** **Живая проверка на аккаунте владельца** (чат 4, Р-17): 10–15 голосовых одного чата, тратит
   слоты; на бесплатном аккаунте — недельную квоту. Рекомендация: разрешить, на Premium-аккаунте,
   в Claude Code на этой машине. Без «ок» — чат 4 её пропускает.

## Где работать

- Репозиторий проекта, ветка `feat/transcription-floodgate` от свежего `main`
  (`git pull` → `git switch -c feat/transcription-floodgate`). Чаты 2–4 продолжают в ней.
- Один PR в `main` в конце (чат 4). Прямые коммиты в `main` — только `.md`/`.gitignore`
  (pre-commit; один раз `git config core.hooksPath .githooks`).
- Окружение (`CLAUDE.md`, «Разработка»): `.venv/bin/python -m pip install -e ".[dev]"` после смены
  пина; тесты — `.venv/bin/python -m pytest`. Тесты в сеть не ходят.
- Коммиты — по-русски, как в истории проекта; трейлер
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` (если в задании оркестратора другой —
  по заданию).
- `.env`-файлы не читать никаким инструментом; рекурсивный `grep` — только с `--exclude='*.env*'`
  или `--include=`. `~/telegram-mcp-ag/config.env` не читать и сессию оттуда не копировать.

## Что входит

- Пин апстрима v3.5.26 → v3.5.35, новые инструменты по Р-14 (чат 1).
- `transcribe_voice_messages` (Р-4…Р-8, чат 2):
  - запрос — `telegram_mcp.transcription._send_transcribe_request` (слот `transcribe` на каждую
    посылку); сторожа контракта (Р-2);
  - раунды: отправить порцию, ждать `UpdateTranscribedAudio` вместе, один запасной запрос;
  - бюджет времени от `runtime.tool_time_left()` с запасом 5 с;
  - нет слота — подождать внутри вызова, если успеваем, иначе остаток и `retry_after`;
  - FloodWait — на каждом сообщении: стоп отправки, готовое сохраняется, остаток и `retry_after`,
    флуд — во FloodGate через `log_and_format_error`;
  - `pending` — не в `text`, а в `partial_text` с пометкой, id — в остаток и `next_call`.
- Ошибки и тексты (Р-9…Р-13, чат 3): `MSG_VOICE_TOO_LONG`, `TRANSCRIPTION_FAILED`,
  `MSG_VOICE_MISSING`, прочие `RPCError` — на сообщении, понятным текстом; длинные записи
  бесплатного аккаунта — отсекаются до запроса; без обрезки на 4096, `truncated`; `user_message`;
  `check_transcription_access` без неподтверждённого про Premium.
- Скилл `telegram-digest` 1.8, `TECHNICAL.md`, `README.md` (Premium), `CHANGELOG.md`, версия 0.10.0
  в двух местах, PR (чат 4).

## Что не входит

- Включение расшифровки апстрима (`transcribe_voice`, `TELEGRAM_TRANSCRIBE=auto`/`on-demand`, кэш
  SQLite, `view_video`) — остаётся выключенным (Р-3).
- Своя копия отправителя или PR в апстрим, делающий его публичным (Р-2).
- Смягчение автомата-выключателя FloodGate (указание владельца 2).
- Своя память «нельзя до …» поверх кэша Telethon и гейта (Р-7 п. 5).
- (снято, Р-18) Поддержка `TELEGRAM_ALLOWED_FOLDERS` при ленивом подключении — теперь делается в
  этой фазе.
- Свежая проверка Premium вместо кэша на сессию, «ограничение до …» в
  `check_transcription_access` (Р-13).
- Перевод существующих английских текстов квоты и неподдерживаемого медиа (Р-12).
- Тег `v0.9.0`/`v0.10.0` и слияние PR — владелец.

## Опирается на

- **Фаза 01** (апстрим, слит 17.12.2026, коммит `e2eb3ca`, релиз v3.5.35): категория FloodGate
  `transcribe` 9/32 с; слот на каждую реальную посылку `TranscribeAudioRequest`
  (`_send_transcribe_request` через `cl._call(SimpleNamespace(send=...), request,
  flood_sleep_threshold=0)`, включая повторы Telethon); FloodWait не просыпается; ожидание
  `UpdateTranscribedAudio` до 30 с и один запасной запрос; бюджет времени prefetch
  (`runtime.tool_time_left()`, ContextVar `_TOOL_DEADLINE`, запас 5 с). Подробности —
  `01-decisions.md`, Р-2…Р-4, Р-8, Р-9; находки ревью И-2 (обновление во время запасного запроса,
  второй `transcription_id`), И-4 (флуд параллельного вызова).
- **Исследование** [`docs/voice-transcription-strategy.md`](../../docs/voice-transcription-strategy.md):
  §2 (лимит 10 за ~31 с; что такое `UpdateTranscribedAudio`; `FloodPremiumWaitError` — не подкласс
  `FloodWaitError`), §3 (пачки, запасной запрос через ~30 с, что делать при FloodWait), §4 (длинные
  записи, 4096), §5 (формат ответа), §6 (скилл и `check_transcription_access`), §7 (минимум тестов).
- `TODO-upstream-bump.md`, этапы B (обновление пина) и E (документы и релиз).
- `CLAUDE.md` проекта — инварианты 1, 3, 4, 5, 7, 8, 9; разделы «Разработка», «Релиз».

### Что есть в нашем коде (проверено 18.12.2026, `main` = `1fef366`)

- `pyproject.toml`: `version = "0.9.0"`, пин
  `telegram-mcp @ git+https://github.com/chigwell/telegram-mcp.git@5c044a13d59a093869d6764c8278667a01e3c5af`.
  `src/telegram_mcp_ag/__init__.py` — `__version__`. Тег `v0.9.0` не поставлен.
- `src/telegram_mcp_ag/server.py`:
  - ~41–48: `os.environ["TELEGRAM_TRANSCRIBE"] = "off"` (оставить, Р-3);
  - ~301–325: `_HIDDEN_UPSTREAM_TOOLS` (`transcribe_voice`, `view_video`, … — оставить);
  - ~370–386: константы (`DEFAULT_MAX_RUNTIME_SECONDS = 100`, `DEFAULT_RETRY_COUNT = 4`,
    `DEFAULT_RETRY_DELAY = 2.0`, `SUPPORTED_MEDIA_KINDS = {"voice", "video_note", "audio"}`);
  - ~388–472: состояние аккаунта (`_ACCOUNT_STATE` по `id(cl)`, `_get_is_premium` — кэш на сессию,
    `_get_trial_limits` — `help.getAppConfig`, `_record_trial_state`, тексты квоты);
  - ~512–534: `_transcription_payload` — `sanitize_user_content(text)` с 4096 по умолчанию,
    записывает поля квоты из ответа;
  - ~568–589: `_transcribe_one_message` — опрос `cl(TranscribeAudioRequest)` до `retry_count + 1`
    раз через `retry_delay`, выход при `pending=False` **или непустом тексте** (ошибка Р-8);
    слота нет, FloodWait не ловится;
  - ~592–645: `check_transcription_access` — для Premium «no weekly quota or duration limit
    applies» (Р-13);
  - ~648–851: `transcribe_voice_messages` — до 50 id; разбор id и медиа; отсечка по известной квоте
    (`_split_entries_by_quota`); порции `_chunk_message_entries`; на сообщении ловятся только
    `asyncio.TimeoutError` и `PremiumAccountRequiredError`, всё прочее (FloodWait, `RPCError`)
    уходит в общий `except` → `log_and_format_error`, и готовое теряется; `pending` попадает в
    `processed_message_ids`.
- `src/telegram_mcp_ag/accounts.py::with_account` — наша замена апстримовского: ставит
  `runtime._CURRENT_ACCOUNT` (нужно `_send_transcribe_request` для слота), гейт инструмента
  (`_floodgate_defer`/`_floodgate_settle`), ловит вылетевший `TelegramRateLimitedError`.
- `src/telegram_mcp_ag/config.py`: `FILE_TOOLS`, `file_tools_enabled()`, `download_media_enabled()`.
- `src/telegram_mcp_ag/connections.py::session_error_kind(error)` — ошибки сессии (Р-9).
- Тесты: `tests/test_server.py` — только юнит-тесты помощников (`_message_media_kind`,
  `_chunk_message_entries`, `_split_entries_by_quota`, тексты квоты); **поведенческих тестов
  `transcribe_voice_messages` нет**. `tests/test_upstream_surface.py` — список инструментов по
  режимам и `test_upstream_transcription_cannot_be_turned_back_on`. `tests/conftest.py` — фикстура
  `_reset_floodgate` (сбрасывает гейт и автомат после каждого теста). `tests/test_skill_zip.py` —
  `SKILL_VERSIONS` с хешами.
- Скилл `.claude/skills/telegram-digest/SKILL.md` (1.7), раздел «Расшифровка голосовых, кружков и
  аудио» (~104–123): п. 3 «один вызов со всем списком, до 50 id», п. 5 «`pending` — через пару
  секунд повторить 2–3 раза»; раздел «Ответ „подождите“» (~85). Zip —
  `.claude/skills/telegram-digest-skill-1.7.zip`, сборка `.claude/skills/build_zip.py`.
- `TECHNICAL.md` ~95–103: про исследование «это исследование и план: код по нему ещё не менялся».
- `README.md` ~262–272: «С Telegram Premium — расшифровка без ограничений».

### Что есть в апстриме v3.5.35 (`eb98c004cf012e2aa52c4065bd5d65ec59e8779f`, проверено 18.12.2026)

- `telegram_mcp/transcription.py`:
  - `_send_transcribe_request(cl, request)` — слот `TRANSCRIBE_FLOODGATE_CATEGORY` перед каждой
    посылкой (метка — `_CURRENT_ACCOUNT.get()`; без метки слот не берётся); перед слотом сверяет
    `cl._flood_waited_requests` (флуд параллельного вызова → `_CachedFloodWait`); FloodWait из
    посылки → запись `cl._flood_waited_requests[CONSTRUCTOR_ID]` и `FloodWaitError` наружу без сна;
    кэшированный флуд без посылки → `runtime._CachedFloodWait(seconds)`; нет слота →
    `TelegramRateLimitedError(label, "transcribe", wait)` (атрибут `retry_after_sec`). Прочие
    `RPCError` (`PremiumAccountRequiredError`, `MSG_VOICE_TOO_LONG`…) проходят как есть. Возвращает
    сырой `messages.TranscribedAudio`.
  - `_transcribe_via_telegram` — образец ожидания (обработчик до запроса, `finished` по
    `transcription_id`, проверка `finished` и после запасного запроса, по обоим id). Не вызывать
    (Р-1), но читать как образец.
  - `_UPDATE_WAIT_SECONDS = 30.0`, `_PREFETCH_TOOL_MARGIN_SECONDS = 5.0`.
- `telegram_mcp/runtime.py`: `TRANSCRIBE_FLOODGATE_CATEGORY = "transcribe"`;
  `tool_time_left() -> Optional[float]`; `FLOOD_WAIT_ERRORS = (FloodWaitError,
  FloodPremiumWaitError, _CachedFloodWait)`; `_CURRENT_ACCOUNT`; `is_premium_rpc_error(error)`;
  `log_and_format_error` — для `FLOOD_WAIT_ERRORS` вызывает `_flood_wait_message` →
  `_floodgate_report_flood` (ставит `_FLOOD_SEEN`, `gate.note_flood`, автомат) и возвращает
  «Rate limit exceeded (FloodWait): … waiting N seconds …»; для `TelegramRateLimitedError` — текст
  FloodGate без записи флуда. `_install_annotation_hook()` выполняется при импорте и оборачивает
  **все** инструменты в таймаут 55 с (`TELEGRAM_TOOL_TIMEOUT_SECONDS`).
- `sanitize.py::sanitize_user_content(text, max_length=4096, …)`: при превышении —
  `text[:max_length] + "... [truncated]"`; пустое → `"[empty]"`.
- Новое между v3.5.26 и v3.5.35 (26 коммитов): `get_post_comments` (чтение), `list_stories`,
  `get_stories_feed` (чтение), `download_story` (пишет файл, не read-only), `set_chat_username`
  (изменяющий), `TELEGRAM_ALLOWED_FOLDERS` (`runner._main` зовёт `folder_allowlist.install` для
  всех клиентов при старте, если переменная задана), `TELEGRAM_ENV_FILE`. Сигнатура и тело
  `with_account` апстрима не изменились (diff пуст).

## Факты из документации и окружения

- `messages.transcribeAudio` — ошибки `MSG_VOICE_TOO_LONG`, `TRANSCRIPTION_FAILED`,
  `PREMIUM_ACCOUNT_REQUIRED`, `MSG_VOICE_MISSING`; готовый текст приходит `updateTranscribedAudio`
  с тем же `transcription_id` (https://core.telegram.org/method/messages.transcribeAudio,
  https://core.telegram.org/api/transcribe; выписано в исследовании §1–2).
- Конфиг клиента: `transcribe_audio_trial_duration_max` (по умолчанию 300 с),
  `transcribe_audio_trial_weekly_number` (https://core.telegram.org/api/config; исследование §1).
- Telethon 1.45.0 (в `.venv` проекта): в `telethon.errors.rpcerrorlist` есть
  `PremiumAccountRequiredError`, **нет** классов для `MSG_VOICE_TOO_LONG`, `TRANSCRIPTION_FAILED`,
  `MSG_VOICE_MISSING` — они приходят общим `RPCError` с `.message` (проверено 18.12.2026). Апстрим
  v3.5.35 требует `telethon>=1.45.0` — после смены пина сверить версию в `.venv`.

## Инварианты

- Инварианты `CLAUDE.md` проекта — все; особенно 1 (read-only по умолчанию), 3 (пин по SHA,
  точка интеграции), 4 (проверять до запроса), 5 (одна сессия — одна машина), 8 (сервер при старте
  в Telegram не ходит), 9 (секреты входа не через переписку).
- `TELEGRAM_TRANSCRIBE` принудительно `off`; `transcribe_voice`, `view_video` скрыты (Р-3).
- Каждый `TranscribeAudioRequest` нашего сервера уходит только через `_send_transcribe_request`;
  прямых `cl(functions.messages.TranscribeAudioRequest(...))` не остаётся.
- Максимум 2 запроса на сообщение без сбоев (первый + запасной).
- `pending`-текст никогда не попадает в `text` (Р-8).
- Ошибка одного сообщения не теряет готовое остальных; ошибки сессии — по-прежнему на весь вызов
  с командой повторного входа.
- Пачка до 50 id; аудиофайлы (`audio`) поддерживаются; квота бесплатного аккаунта учитывается.
- Автомат-выключатель FloodGate — как в апстриме.
- В логах и в `error` — без id сообщений, текста исключений и текста расшифровок (как в апстриме:
  только код ошибки Telegram).

## Ловушки

- **Обработчик до запроса.** Обновление может прийти раньше, чем корутина получит ответ на запрос —
  ставить `add_event_handler` до первой посылки, снимать в `finally` (и при отмене). Тип события в
  `remove_event_handler` — тот же объект `events.Raw(...)`, что при добавлении (И-2 фазы 01).
- **Обновление во время запасного запроса / второй `transcription_id`.** После запасного запроса и в
  его `except` проверять пришедшие итоги по обоим id (И-2 фазы 01; образец —
  `_transcribe_via_telegram` апстрима).
- **Промежуточные обновления** (`pending=True`, растущий текст) — не итог; брать их только как
  `partial_text` (Р-8).
- **`TimeoutError` — подкласс `Exception`.** Ловить `asyncio.TimeoutError`/`TimeoutError` своего
  `wait_for` до общих веток; внешнюю отмену (`CancelledError`) не глотать.
- **`FloodPremiumWaitError` не подкласс `FloodWaitError`** — ловить `runtime.FLOOD_WAIT_ERRORS`
  (исследование §2).
- **`TelegramRateLimitedError` нельзя выпускать из инструмента**, если готовое надо сохранить:
  `accounts.with_account` поймает его и вернёт голый текст FloodGate без расшифровок. Ловить на
  сообщении (Р-6).
- **Ошибки сессии не ловить как `RPCError` сообщения** — иначе пропадёт сообщение о повторном
  входе (`connections.session_error_kind`, Р-9).
- **`tool_time_left()` — `None` в тестах и при `TELEGRAM_TOOL_TIMEOUT_SECONDS<=0`**: тогда бюджет —
  только `max_runtime_seconds` (Р-5). В тестах с дедлайном ставить `runtime._TOOL_DEADLINE`
  вручную (токен и `reset`) или вызывать через обработчик `CallToolRequest`
  (`runtime.mcp._mcp_server.request_handlers[CallToolRequest]`).
- **Время в тестах.** Фаза 01 наступила на нестабильность: первое обращение к SQLite занимало до
  2,4 с, реальный дедлайн 1 с давал флейк (И-5). Не строить тесты на реальных коротких дедлайнах:
  сдвигать часы (`loop.time` через фейк) или патчить `asyncio.sleep`/ожидание; события, которые
  должны «никогда не прийти», — с запатченными 30 с ожидания.
- **Гейт общий для тестов.** `conftest._reset_floodgate` сбрасывает его после теста; тест, который
  заполняет бюджет `transcribe`, делает это через `runtime._floodgate()` и
  `try_floodgate_budget_admission(label, "transcribe")` с заданной меткой (`_CURRENT_ACCOUNT`).
- **Поддельный клиент для `_send_transcribe_request`** должен иметь `_call(sender, request,
  **kw)` → `await sender.send(request)`, `_flood_waited_requests = {}`, `_sender`, а также
  `add_event_handler`/`remove_event_handler`, учитывающие тип события (образец — фейки фазы 01 в
  тестах апстрима `tests/test_voice_transcripts.py`, `_TranscribingClient`). В коде сервера не
  обходить отсутствие атрибутов через `hasattr`.
- **Несколько процессов на одной сессии** (Claude Desktop, `TELEGRAM_SESSION_LOCK=shared`):
  обновление может уйти в другой процесс — тогда ждём 30 с и шлём запасной запрос; гейт у каждого
  процесса свой, поэтому настоящий FloodWait там вероятнее. Раунды (Р-4) делают потерю обновления
  дешёвой (30 с на раунд, а не на сообщение). Не «чинить» иначе.
- **`log_and_format_error` у нас пропатчен** (`server.py::_patch_log_and_format_error`, сообщение о
  повторном входе) — вызывать имя модуля `server.log_and_format_error`, как остальной код.
- **`sanitize_user_content` пустого возвращает `"[empty]"`** — сохранять нынешнее «пустой текст →
  `""`».
- **Скилл и zip:** правка `SKILL.md` без нового `metadata.version`, без пересборки zip и без хеша в
  `SKILL_VERSIONS` валит `tests/test_skill_zip.py`.
- **Версия в двух местах** — `pyproject.toml` и `__init__.py`; расхождение ловит
  `test_package_version_matches_pyproject`.
- **`TELEGRAM_ALLOWED_FOLDERS`** при заданной переменной: апстрим при старте читает папки всех
  клиентов, а наши не подключены (Р-14). Проверить, что старт не ходит в Telegram и не падает.

## Задачи

### Чат 1 — обновление пина до v3.5.35

База ревью — HEAD ветки на старте чата.

- [x] Ветка `feat/transcription-floodgate` от свежего `main`.
- [ ] `pyproject.toml`: пин → `eb98c004cf012e2aa52c4065bd5d65ec59e8779f` (комментарий рядом, если
      есть, — v3.5.35). Переустановить пакет в `.venv`; сверить версию Telethon (`>=1.45.0`).
- [ ] `tests/test_upstream_surface.py`: новые инструменты по Р-14 — `get_post_comments`,
      `list_stories`, `get_stories_feed` видны в `read-only`; `set_chat_username`,
      `download_story` — нет; `transcribe_voice`, `view_video` по-прежнему скрыты во всех режимах.
      Правки `_HIDDEN_UPSTREAM_TOOLS` — только если тест покажет инструмент, который по Р-14 надо
      скрыть.
- [ ] `config.FILE_TOOLS` += `download_story` (по рекомендации к открытому вопросу 1; если владелец
      ответил иначе — по ответу) + тест `file_tools_enabled("read-only+download_story")`; строка в
      инварианте 1 `CLAUDE.md` и в `SECURITY.md`/`README.md`, где перечислены
      `download_media`/`export_chat_history`.
- [ ] `TELEGRAM_ALLOWED_FOLDERS`: тест или проба старта (`.github/scripts/probe_server.py` или
      подпроцесс, как в `test_upstream_surface.py`) — с заданной переменной сервер стартует и не
      подключает клиентов; результат — строкой в «Итог чата 1» (документ — чат 4).
- [ ] Полный прогон `.venv/bin/python -m pytest`; падения из-за обновления — чинить (как этап B
      `TODO-upstream-bump.md`).
- [ ] Код-ревью коммитов чата (Р-16): агент на Opus, `/code-review xhigh <первый>^..<последний>
      --max-findings 8`; находки — в `02-decisions.md`, раздел И-1; исправления — отдельным коммитом.
- [ ] «Итог чата 1» в этом файле, коммит.

**Готово:** пин на v3.5.35, весь набор тестов зелёный, поверхность инструментов зафиксирована
тестом, ревью пройдено.

### Чат 2 — ядро: отправитель апстрима, раунды, ожидание, бюджет, слоты, FloodWait, `pending`

- [x] Импорт `from telegram_mcp.transcription import _send_transcribe_request` (после импорта
      `runtime`, рядом с остальными импортами апстрима в `server.py`) с комментарием: почему
      приватное имя и где сторожа (Р-2).
- [x] Сторожа (Р-2, п. 1–2) — в `tests/test_upstream_surface.py` или отдельном файле с той же
      пометкой «упал после обновления SHA — читать diff `telegram_mcp/transcription.py`».
- [x] Вместо `_transcribe_one_message` — раунды по Р-4: обработчик на вызов, отправка порции,
      совместное ожидание до 30 с (константа модуля), один запасной запрос, проверка итогов по
      обоим `transcription_id`.
- [x] Бюджет времени по Р-5 (`_runtime.tool_time_left()`, запас 5 с — константа модуля);
      `retry_count`/`retry_delay` приняты и не используются, из `next_call` убраны, docstring
      поправлен.
- [x] Нет слота — Р-6; FloodWait — Р-7 (включая вызов `log_and_format_error` для записи флуда).
- [x] `pending` — Р-8: `text: ""`, `partial_text` + `note`, id в `remaining_message_ids` и
      `next_call`.
- [x] Поля ответа `stopped_reason`, `retry_after` (Р-12); `user_message` — заготовкой, тексты
      доводит чат 3 (можно сразу финальные, если укладывается).
- [x] Тесты на поддельном клиенте (без сети), минимум:
      1) все сообщения готовы сразу → 1 посылка на сообщение, `complete: true`;
      2) `pending` → итоговое обновление приходит до ответа на запрос / после / во время запасного
         запроса → текст из обновления, посылок ≤ 2;
      3) обновление не пришло → ровно один запасной запрос; всё ещё `pending` → `text == ""`,
         `partial_text` есть, id в `remaining_message_ids` и `next_call`;
      4) промежуточное обновление (`pending=True`) не принимается за итог;
      5) FloodWait на 3-м сообщении из 6 → первые два в `messages` с текстом, 3–6 в остатке,
         `retry_after == seconds`, `stopped_reason == "flood_wait"`, после флуда посылок нет;
         `FloodPremiumWaitError` и `_CachedFloodWait` — так же; флуд записан во FloodGate
         (`runtime._FLOOD_SEEN` или состояние гейта/автомата);
      6) бюджет `transcribe` заполнен, `retry_after_sec` не укладывается в бюджет → посылок нет,
         `stopped_reason == "rate_limit"`, `retry_after`; укладывается → сон (запатчен) и посылка;
      7) бюджет времени: дедлайн инструмента задан и близок → остаток в `next_call`,
         `stopped_reason == "time_budget"`, обработчиков на клиенте не осталось;
      8) отмена вызова посреди ожидания → обработчик снят, `CancelledError` наружу;
      9) квота: `PremiumAccountRequiredError` на 2-м → остальные с текстом квоты, как раньше;
      10) старые `retry_count`/`retry_delay` в аргументах принимаются.
- [ ] Код-ревью (Р-16): `--max-findings 11`; находки — И-2.
- [ ] «Итог чата 2», коммит.

**Готово:** все запросы идут через `_send_transcribe_request`; опроса нет; на FloodWait, нехватке
слота и конце времени вызов возвращает готовое и точный остаток; `pending` не в `text`; тесты выше
зелёные вместе со всем набором; ревью пройдено.

### Чат 3 — ошибки Telegram, длинные записи, тексты

- [x] Р-9: на сообщении — `RPCError` по `.message` (`MSG_VOICE_TOO_LONG`, `TRANSCRIPTION_FAILED`,
      `MSG_VOICE_MISSING`, прочие) → `error` по-русски с советом про аудиофайл (учитывая, включён
      ли `download_media`, через `config`); ошибки сессии — мимо, в общий `except`.
- [x] Р-10: не-Premium и `duration` больше известного `max_trial_duration_seconds` → `error` без
      запроса.
- [x] Р-11: `TRANSCRIPT_MAX_CHARS = 100_000`, `truncated` у готовых элементов.
- [x] Р-12: финальные `user_message` для `flood_wait`/`rate_limit`/`time_budget` — по-русски, без
      слов «FloodWait», «API», «квота запросов»; минуты при > 90 с.
- [x] Р-13: `check_transcription_access` — новый `note` для Premium, docstring.
- [x] Тесты: 1) каждая из трёх ошибок → понятный текст, остальные сообщения пачки расшифрованы;
      2) прочий `RPCError` → код в скобках, без текста исключения; 3) ошибка сессии → ответ с
      командой повторного входа (как в `tests/test_lost_account.py`/`test_relogin_hint.py`);
      4) длинная запись бесплатного аккаунта → `error`, посылки нет; у Premium — посылка есть;
      5) текст `"слово " * 5000` → целиком, `truncated: false`; длиннее предела → `truncated: true`
      (исследование §7, тест 6); 6) `user_message` без запрещённых слов; 7) `check_transcription_access`
      для Premium — без «no … duration limit».
- [ ] Код-ревью (Р-16): `--max-findings 9`; находки — И-3.
- [ ] «Итог чата 3», коммит.

**Готово:** ни одна ошибка Telegram на отдельном сообщении не роняет пачку и не показывается
пользователю кодом без объяснения; длинные тексты приходят целиком; `check_transcription_access`
не обещает лишнего; тесты зелёные; ревью пройдено.

### Чат 4 — скилл, документы, версия, PR

- [ ] Скилл `telegram-digest` → 1.8 (раздел «Расшифровка»):
      - убрать п. 5 (ручной повтор `pending` через пару секунд);
      - `complete: false` → повторить `next_call`; есть `retry_after` — подождать столько (долго —
        сказать пользователю), не раньше и не в цикле; пока есть прогресс;
      - вернулась часть — назвать пользователю, сколько расшифровано, сколько осталось и когда
        можно продолжить (`user_message` сервера);
      - `partial_text` — неполный текст: не цитировать как сказанное целиком, пометить;
      - `truncated: true` — сказать, что текст обрезан;
      - «один вызов со всем списком, до 50 id» — оставить (темп держит сервер).
      Пересобрать zip, хеш в `SKILL_VERSIONS`.
- [ ] `TECHNICAL.md`: раздел про `transcribe_voice_messages` — описание сделанного (слот на каждую
      посылку через функцию апстрима, ожидание события, раунды, бюджет времени, FloodWait с
      остатком, `pending`, `truncated`), убрать «код по нему ещё не менялся»; строка про
      `TELEGRAM_ALLOWED_FOLDERS` — уже внесена в чате 1 (Р-18: папки читаются при первом
      подключении аккаунта), здесь только сверить; факт проверки 17.12.2026 (12 записей 5–99 с без обрезки;
      `pending`-текст не выдаётся как готовый).
- [ ] `README.md` ~262–272: Premium — «недельной квоты нет; предел длины Telegram не публикует»
      (Р-13).
- [ ] Версия 0.10.0 в `pyproject.toml` и `__init__.py`; `CHANGELOG.md` — запись `## 0.10.0 — <дата>`
      (апстрим v3.5.26 → v3.5.35; новые инструменты; расшифровка под лимитом; ничего не теряется при
      «подождите»; длинные тексты целиком; понятные отказы) и строка в «Что умеет сейчас».
- [ ] Полный прогон тестов.
- [ ] Живая проверка по Р-17 — только если владелец дал «ок» (открытый вопрос 2); иначе пропустить
      и записать. Если задан `TELEGRAM_ALLOWED_FOLDERS`: проверить, что папки читаются сразу после
      подключения и что приходит `UpdateDialogFilter` (правка папки меняет доступ без перезапуска).
- [ ] Пуш ветки, PR в `main` (описание по-русски: что, почему, ссылка на этот план, как проверено;
      в конце строка `🤖 Generated with [Claude Code](https://claude.com/claude-code)`); дождаться
      проверок `tests-passed` и `install`. Красное — чинить (ревью правок с K = 6).
- [ ] «Итог реализации» ниже, статус фазы в `PLAN.md` («PR открыт, ждёт ок владельца»), коммит.
      **Остановиться: PR не сливать, тег не ставить.**

**Готово:** PR в `main` открыт, `tests-passed` и `install` зелёные, скилл 1.8 и документы описывают
сделанное. Слияние и тег — после «ок» владельца.

## Критерии приёмки

- [ ] При пачке из 26 голосовых на Premium-аккаунте → ни одного запроса сверх 9 за 32 с (по гейту),
      готовое возвращается, остаток — в `next_call`; повтор `next_call` добирает остальное.
- [ ] При FloodWait на середине пачки → в ответе готовые расшифровки, остаток id, `retry_after`,
      понятный `user_message`; после флуда в этом вызове нет запросов.
- [ ] При нехватке слота FloodGate → вызов либо дожидается слота в пределах своего времени, либо
      возвращает готовое, остаток и `retry_after`; голого «Rate limit exceeded» вместо расшифровок нет.
- [ ] При записи, оставшейся `pending` → `text` пуст, частичный текст — в `partial_text` с пометкой,
      id — в остатке.
- [ ] При расшифровке длиннее 4096 знаков → текст целиком, `truncated: false`.
- [ ] При `MSG_VOICE_TOO_LONG`/`TRANSCRIPTION_FAILED` на одном сообщении → понятный текст на нём,
      остальные расшифрованы.
- [ ] При бесплатном аккаунте и записи длиннее предела → отказ без запроса к Telegram.
- [ ] При отозванной сессии → по-прежнему сообщение с командой повторного входа.
- [ ] При `TELEGRAM_TRANSCRIBE=auto` в окружении → `transcribe_voice` не появляется, авторасшифровки
      нет (существующий тест).
- [ ] `check_transcription_access` для Premium → без обещания «без ограничений длины».
- [ ] В коде нет прямых `TranscribeAudioRequest` мимо `_send_transcribe_request`.

## Как проверить

```bash
.venv/bin/python -m pytest
grep -n "TranscribeAudioRequest" src/telegram_mcp_ag/server.py   # только внутри вызова _send_transcribe_request
grep -n "5c044a1\|eb98c004" pyproject.toml                         # только новый SHA
.venv/bin/python .claude/skills/build_zip.py && git status --short .claude/skills  # zip не меняется после сборки
```

Успех: все тесты зелёные; на PR проверки `tests-passed` и `install` зелёные.

## Отступления

Отступить от `02-decisions.md` — только обосновав в «Итоге чата» и, если это меняет поведение для
пользователя или инвариант, спросив владельца через оркестратора. Имена функций, разбиение на
помощники, форма фейков в тестах — на усмотрение исполнителя.

## Кандидаты в PR апстрима (после фазы 02)

1. Папки `TELEGRAM_ALLOWED_FOLDERS`: при неудачном чтении на старте чаты из папок закрыты до правки
   папки — нет повтора и признака «загружено», чтение только при старте. Наш обход — обёртка над
   приватными `_load_members`/`_log_unreadable` и копия обработчика из `install`.
   **20.12.2026: вопрос автору — issue chigwell/telegram-mcp#655** (задумано ли так; примет ли PR
   с признаком «загружено» и повторным чтением через `refresh`). PR — после ответа.
2. Залипание пробы автомата в `runtime._check_resolve_floodgate`: `breaker.check("resolve_username",
   label)` выдаёт пробу, а `_floodgate_settle` закрывает её под именем внешнего инструмента
   (`get_chat` и т. п.). После flood на resolve и истёкшего cooldown поиск по @username навсегда
   отвечает «подождите 2 с» до перезапуска. Также утечки пробы при отказе `resolve_guard` и при
   не-flood ошибке. **20.12.2026: PR chigwell/telegram-mcp#654** (ветка
   `fix/resolve-breaker-probe` форка): проба закрывается вызовом, которому выдана; без ответа —
   возвращается без включения автомата. Ждёт ревью; после слияния — обновить пин.

## Открытые вопросы (по ходу)

- Приходят ли `UpdateTranscribedAudio` при нашем ленивом подключении — видно только вживую (Р-17).
  Если нет — каждый `pending` ждёт 30 с и уходит на запасной запрос; записать в «Итог», не чинить
  в этой фазе.
- Если сторож Р-2 или тест апстрима покажет, что `_send_transcribe_request` в v3.5.35 ведёт себя не
  так, как описано выше, — остановиться и сообщить оркестратору (не копировать функцию молча).

## Итог реализации

Заполняет исполнитель в конце фазы (10–15 строк). Каждый чат в конце добавляет сюда короткий
подраздел `### Итог чата N` (сделано, отступления, коммиты, находки ревью), как в фазе 01.

### Итог чата 1

- **Доработка по ревью папок №5.** Проба автомата возвращается только вызовом, которому её выдал
  `check` (признак до/после `_floodgate_defer`), а не любым, кто ушёл рано; сторож приватных имён
  автомата (Р-19).

- **Доработка по ревью папок №4.** Проба автомата FloodGate возвращается (без записи успеха), если
  вызов отменён или аккаунт недоступен до обращения к инструменту (Р-19); `install=True` вешает
  обработчик папок, даже когда фоновое чтение уже идёт (Р-18).

- **Доработка по ревью папок №3 — фоновое чтение.** Архитектура сменена (решение владельца
  19.12.2026): папки читаются фоновой задачей (одна на аккаунт), подключение/повтор/активация ждут
  её ≤ 5 с и не отменяют; замена `flood_sleep_threshold` убрана целиком; метка pending ставится до
  чтения и снимается только при отсутствии сбоя и актуальном поколении; хранилище по клиенту —
  `WeakSet`; тесты-сторожа на приватные имена апстрима в `test_upstream_surface.py`. См. Р-18.

- **Доработка по ревью папок №2.** Режим входа: обработчик `UpdateDialogFilter` вешается
  (`install`, один раз на клиент); сбой первого чтения папок повторяется при обращении к аккаунту;
  (замена `flood_sleep_threshold` из этой доработки снята в №3.) См. Р-18.

- **Доработка по ревью: папки (Р-18).** `TELEGRAM_ALLOWED_FOLDERS` при ленивом подключении:
  `connections.load_folders` читает папки аккаунта (`folder_allowlist.refresh`) после подключения и
  после входа по QR в чате; сбой не ломает подключение и не открывает доступ. Тесты — в
  `tests/test_lazy_connect.py`; слабый тест старта с папками в `test_upstream_surface.py`
  переименован и использует ID `3`. Строка про папки в `TECHNICAL.md` — описание, а не
  «не поддерживается».

- **Сделано:** пин → `eb98c004…` (v3.5.35), в `.venv` переустановлен (`telegram-mcp 3.5.35`, Telethon
  1.45.0 — удовлетворяет `>=1.45.0`). `config.FILE_TOOLS` += `download_story` (решено владельцем
  19.12.2026); инвариант 1 `CLAUDE.md`, `SECURITY.md`, `README.md`, `TECHNICAL.md` дополнены.
  `tests/test_upstream_surface.py`: в `read-only` добавлены `get_post_comments`, `list_stories`,
  `get_stories_feed`; тесты, что `download_story` включается только по имени, `set_chat_username`
  не в `read-only`, папки загрузки настраиваются при `download_story`; `transcribe_voice`/`view_video`
  по-прежнему скрыты (`_HIDDEN_UPSTREAM_TOOLS` не менялся). `tests/test_config.py` обновлён.
- **`TELEGRAM_ALLOWED_FOLDERS`:** проба (тот же импорт `server`, что у остальных проб) с заданной
  переменной проходит: инструменты регистрируются, в Telegram никто не ходит. Это не полный старт
  `runner._main`, где апстрим зовёт `folder_allowlist.install` — реальный старт не пробовался;
  вывод про «не подключает клиентов» основан на инварианте 8, не на запуске.
- **Тесты:** `.venv/bin/python -m pytest` — 565 passed, 2 skipped, 0 failed.
- **Отступления:** `TECHNICAL.md` правлен уже в чате 1 (строка про `download_story` в разделе
  файловых инструментов) — чтобы документы не расходились с `FILE_TOOLS`; остальное в `TECHNICAL.md`
  — чат 4. Код-ревью (Р-16) не запускалось по заданию оркестратора — его делает отдельный агент.
- **Коммиты:** см. `git log feat/transcription-floodgate`.

### Итог чата 2

- **Сделано.** `transcribe_voice_messages` переписан на `_TranscriptionRun` (`server.py`): каждый запрос —
  через `telegram_mcp.transcription._send_transcribe_request` (слот на посылку; прямых
  `TranscribeAudioRequest` мимо него нет, это проверяет тест); обработчик `UpdateTranscribedAudio` — один
  на вызов, ставится до первой посылки, снимается в `finally` (в том числе при отмене); раунд = порция
  `_chunk_message_entries`: отправка, общее ожидание итогов до 30 с, один запасной запрос, проверка итогов
  по обоим `transcription_id`; бюджет — `min(старт + max_runtime_seconds, старт + tool_time_left() − 5 с)`;
  нет слота — сон внутри вызова, если укладывается, иначе `stopped_reason: "rate_limit"` и `retry_after`;
  FloodWait (в том числе `FloodPremiumWaitError` и `_CachedFloodWait`) — стоп отправки, готовое
  сохраняется, флуд передан во FloodGate через `log_and_format_error`; `pending` — `text: ""`,
  `partial_text`, `note`, id в остатке и `next_call`. `retry_count`/`retry_delay` приняты и не
  используются; `next_call` их не содержит. Поля `stopped_reason`, `retry_after`, `user_message` — у
  неполного ответа. Опроса больше нет, `_transcribe_one_message` удалён.
- **Тесты:** `tests/test_transcribe_rounds.py` — 50 тестов на двойнике клиента (сторожа Р-2; пункты 1–10
  плана и сверх них: второй `transcription_id`, флуд на запасном запросе при пришедшем тексте, флуд
  от параллельного вызова, ожидание уже отправленного после флуда, потолок бюджета при ожидании текстов,
  обработчик ставится до запроса). Проверено мутациями (тест падает без правки): текст `pending` как итог,
  снятие обработчика, передача флуда во FloodGate, `tool_time_left`, запасной запрос. Полный прогон
  `.venv/bin/python -m pytest` — **638 passed, 2 skipped, 0 failed** (8 мин 28 с).
- **Отступления:** Р-20 в `02-decisions.md` (12 пунктов). Главные: пир через `get_input_entity` (иначе
  `_call` получил бы «сырой» чат); после любой остановки нет и запасных запросов; квота, исчерпанная
  посреди пачки, больше не оставляет хвост в `remaining_message_ids`; `retry_after` считается от
  момента ответа; убрано поле `attempt`.
- **Код-ревью (Р-16) не запускалось** по заданию оркестратора — его делает отдельный агент (находки →
  И-2 в `02-decisions.md`).
- **Чату 3.** `RPCError` на сообщении ловить в `_TranscriptionRun.run_round` вокруг `self._send` (и в
  `_ask_again`): сейчас всё, кроме квоты и таймаута, вылетает из инструмента и теряет готовое; ошибки
  сессии (`connections.session_error_kind`) не ловить. Отсечка длинных записей бесплатного аккаунта — в
  разборе записей (до `_chunk_message_entries`), `truncated` и предел — в `_clean_transcript` (единственное
  место `sanitize_user_content` для текстов). Тексты `user_message` уже финальные, формулировки — в
  `_incomplete_user_message`/`_wait_phrase`. `check_transcription_access` не тронут.
- **Доработка по ревью чата 2.** (1) `pending` бесплатного аккаунта не теряется при повторе: в состоянии
  аккаунта помнятся (чат, message_id), по которым запрос уже ушёл, — они обходят срез квоты. (2) В конце
  вызова `settle_all` заново проверяет все ещё `pending` записи прошлых раундов (итог мог прийти позже).
  (3) `stopped_reason`/`retry_after` — только у неполного ответа (Р-20 п. 3). Тесты: 3 новых/дополненных,
  падают без правки. Подробности — Р-20 п. 12.
- **Чату 3, приоритетно.** (а) Любое необработанное исключение из `_send`/`_ask_again` сейчас теряет все
  готовые и оплаченные квотой расшифровки вызова — ловить на одном сообщении. (б) Отсечка длинных записей
  бесплатного аккаунта до запроса обязательна: иначе `PremiumAccountRequiredError` по длинной записи
  помечает всё дальнейшее как «квота исчерпана» (Р-20 п. 6). Необязательный совет: читать сообщения одним
  `get_messages(entity, ids=[...])` вместо цикла.
- **Чату 4.** Скилл: `partial_text`/`note`, `complete: false` → `next_call`, `retry_after` не раньше срока;
  п. 5 про ручной повтор `pending` убрать. `TECHNICAL.md`: описание раундов и бюджета. Живая проверка:
  смотреть время вызова при `pending` (ленивое подключение: если обновления не приходят — каждый
  `pending` ждёт полные 30 с и идёт на запасной запрос).

- **Сделано:**
- **Отступления от плана:**
- **Перенесено:**
- **PR / коммиты:**

### Итог чата 3

- **Сделано** (всё в `src/telegram_mcp_ag/server.py`):
  1. **Ошибки Telegram на одной записи (Р-9).** В `run_round` и `_ask_again` любое `Exception` (кроме
     `_RequestTimedOut`, ошибок сессии и отмены) превращается в элемент с `error`: `MSG_VOICE_TOO_LONG`,
     `TRANSCRIPTION_FAILED`, `MSG_VOICE_MISSING` — отдельные тексты с советом про аудио (`_audio_advice`:
     `download_media` включён → «сохранить аудио инструментом download_media»; нет → «владелец включает
     `read-only+download_media` в `TELEGRAM_EXPOSED_TOOLS` файла config.env»); прочие `RPCError` —
     «(код: …)», только имя ошибки; не-RPC (сеть) — «Не удалось связаться с Telegram … (сбой: ИмяКласса)».
     Текст исключения не попадает никуда. Ошибки сессии (`connections.session_error_kind`) пробрасываются
     в общий `except` (команда повторного входа); `CancelledError` не ловится (не `Exception`).
     `PremiumAccountRequiredError` и любой `RPCError` с «PREMIUM» в имени — квота, как прежде.
     На **запасном запросе**: отказ `RPCError` по записи → её `error`; сбой связи → запись остаётся `pending`
     (первый запрос ушёл, текст ещё может прийти).
  2. **Отсечка длинных записей бесплатного аккаунта (Р-10).** До среза квоты: для не-Premium запись с известной
     `duration` больше `max_trial_duration_seconds` (из `_get_trial_limits`, кэш на сессию) — `error` без
     запроса («Запись длиннее, чем берёт бесплатная расшифровка Telegram (предел — 5 минут); с Telegram
     Premium предел выше. …совет про аудио»). Она не занимает место в оставшейся квоте и не может выставить
     «квота исчерпана». Предел или длительность неизвестны, либо чтение предела упало — не отсекаем. Для
     Premium не отсекаем. Уже запрошенные ранее записи (`requested`) не отсекаются.
  3. **Р-11.** `TRANSCRIPT_MAX_CHARS = 100_000`; `_clean_transcript` возвращает `(текст, truncated)`; обрезка наша
     (санитайзер зовётся без предела), маркер `... [truncated]`. Поле `truncated` — у каждого готового элемента
     (`false`/`true`); у `pending`-элементов его нет.
  4. **Р-12** — тексты `user_message` проверены тестом на запрещённые слова (правок не потребовалось).
  5. **Р-13.** Новый `note` у Premium в `check_transcription_access`, docstring про `max_trial_duration_seconds`.
  6. **Необязательное.** Сообщения читаются одним `get_messages(entity, ids=[...])` (порядок и «не найдено» сохранены).
- **Тесты** (`tests/test_transcribe_rounds.py`, +27): по пунктам плана 1–7 и сверх них (повторный запрос,
  сеть, премиум-`RPCError`, отсечка не занимает квоту, предел неизвестен/чтение упало, ровно предел текста,
  невидимые символы, один `get_messages`). Проверено: без правки `server.py` падают 19 из них (сессионные
  тесты — сторожа: проходят и без правки, проверяют, что ошибка сессии не глотается). Полный прогон `.venv/bin/python -m pytest` — **667 passed, 2 skipped, 0 failed** (8 мин 20 с).
- **Отступления:** Р-21 в `02-decisions.md`.
- **Код-ревью (Р-16)** не запускалось по заданию оркестратора (находки → И-3).
- **Чату 4 (что знать скиллу и документам).**
  - Новое поле `truncated` (bool) у каждого готового элемента `messages`; `true` — текст обрезан на 100 000
    знаках, конец — маркер `... [truncated]`; сказать пользователю, что текст неполный.
  - Элемент с `error` по записи теперь бывает и у Telegram-отказов: «слишком длинная», «не смог расшифровать»,
    «нет записи для расшифровки», «отказал (код: …)», «не удалось связаться (сбой: …)». Они в
    `processed_message_ids`, в `remaining_message_ids` их нет, повторять вызов не нужно (кроме сбоя связи —
    можно позже). В тексте уже есть совет про аудиофайл; скилл не должен обещать, что `download_media`
    включён.
  - Запись бесплатного аккаунта длиннее предела — `error` с «Запись длиннее, чем берёт бесплатная
    расшифровка Telegram (предел — N)» без запроса и без траты квоты; предлагать Premium или сохранить аудио.
  - `check_transcription_access` для Premium: `note` на русском, «недельной квоты нет; предел длины Telegram
    не публикует»; `max_trial_duration_seconds` — предел бесплатных, не Premium. README («расшифровка без
    ограничений») — поправить (Р-13).
  - Остаётся на чат 4 всё прежнее из «Итога чата 2» (скилл, `TECHNICAL.md`, живая проверка).
- **Сомнения.** (1) Если длительность записи Telegram не отдал (`duration` нет), а предел превышен,
  `PremiumAccountRequiredError` по-прежнему выглядит как «квота исчерпана» — различить их без отсечки
  нельзя; проверить живьём. (2) Сбой связи на записи считается обработанным (`processed`), а не остатком —
  повтор вручную; можно пересмотреть после живой проверки.

#### Доработка по ревью чата 3 (Р-22)

- **Сделано** (`server.py`, `connections.py`; решения и обоснования — Р-22):
  1. `get_messages`: дубли id во входе убираются, раскладка по `{m.id: m}`, не по позиции.
  2. `_telegram_error_code` — имя по классу через `rpc_errors_dict`; так же «PREMIUM в имени».
  3. По записи обрабатываются только `RPCError` и сбои связи; наш баг (`TypeError` и т. п.) — запись с
     `error` («сбой в самом сервере»), трассировка в stderr, остальные записи и готовое целы.
  4. Сбой связи и переходные ответы (`ServerError`, `TimedOutError`, «Request was unsuccessful») — остановка
     отправки: `stopped_reason: "connection"`, записи в остатке и `next_call`; на запасном запросе — `pending`.
  5. Отсечка по длине перечитывает статус Premium (один `get_me` за вызов, только если есть что отсекать).
  6. `help.getAppConfig` — с таймаутом из бюджета, без сна на FloodWait, отрицательный результат кешируется.
  7. `user_message` считает от остатка и называет отказы отдельно.
  8. M1: `UserDeactivated*Error` → вид `deactivated` (свой текст); прочие 401 → `revoked`.
- **Тесты** (`tests/test_transcribe_rounds.py`, теперь 107): без правки `src` падают 33; остальные новые — сторожа
  («без отказа — без `get_me`» и т. п.) — проходят и так. Полный прогон: 695 passed, 2 skipped.
- **Чату 4 (новое для скилла/документов).**
  - Новый `stopped_reason: "connection"` (без `retry_after`): связь с Telegram прервалась / Telegram временно
    не отвечает; готовое — в ответе, остальное — в `next_call`; повторить чуть позже (не в цикле: если
    повтор снова даёт `connection` без прогресса — сказать пользователю, что связь нестабильна).
  - Сбой связи больше не бывает `error` на записи («не удалось связаться (сбой: …)» убрано). Новая `error`
    на записи: «сбой в самом сервере (сбой: ИмяКласса)… сообщите владельцу» — это наш баг, повторять
    бесполезно, сказать пользователю передать владельцу.
  - `user_message` теперь называет отказы отдельно: «Не удалось расшифровать N записей …: повторять их не
    нужно»; повторять нужно только `remaining_message_ids`.
  - Аккаунт удалён/заблокирован Telegram — отдельный текст (не про перелогин): скилл не должен предлагать
    «войти заново».
  - Дубли id в `message_ids` сервер убирает: в `messages` один элемент на уникальный id.
- **Сомнения.** (1) Если связь лежит долго, каждый вызов тратит время бюджета на первую попытку (до
  `request_timeout`); у Telethon до этого ещё свои повторы (по 2 с). (2) Для `deactivated` сессию не удаляем
  (в отличие от `revoked`): решение владельца не требовалось, но можно пересмотреть.

#### Доработка по ревью №2 чата 3 (Р-23)

- **Сделано** (`server.py`, `connections.py`; обоснования — Р-23):
  1. `help.getAppConfig` читается через обёрнутый отправитель: настоящий FloodWait не проспан, срок кеша —
     срок флуда.
  2. Таймаут запроса — остановка `connection` (запись и следующие в остаток/`next_call`), не `error`.
  3. «Нужен Premium» считается исчерпанной квотой, только если предел и длительность известны и запись не
     длиннее; иначе — `error` по записи, квота цела, остальные идут. Сбой чтения пределов (не флуд) не
     кешируется.
  4. `AuthKeyNotFound` — сессия `REVOKED`; `BadMessageError` — сбой связи.
  5. Квота — только имя `PREMIUM_ACCOUNT_REQUIRED`; `PREMIUM_CURRENTLY_UNAVAILABLE` — как сбой связи.
- **Тесты** (`tests/test_transcribe_rounds.py`, теперь 122; полный прогон: 710 passed, 2 skipped): без правки `src` падают 14, остальные новые —
  сторожа.
- **Чату 4 (новое для скилла/документов).**
  - `stopped_reason: "connection"` теперь и при таймауте запроса, и при `PREMIUM_CURRENTLY_UNAVAILABLE`,
    и при `BadMessageError`: тот же текст «связь прервалась или Telegram временно не отвечает», без
    `retry_after`; повторить чуть позже.
  - Текст «Telegram request timed out» у записи больше не бывает.
  - Новый `error` у записи: «Telegram отказал: запись могла оказаться длиннее бесплатного предела, или кончилась
    недельная квота. Telegram Premium снимает оба ограничения. …совет про аудио». Это отказ по одной записи
    (в `processed_message_ids`, повторять не нужно); остальные записи при нём обрабатываются. Скилл не
    должен утверждать, что квота кончилась: сказать «либо запись длинная, либо квота» и предложить Premium
    или аудио. Готовое «Skipped: the free weekly transcription quota…» остаётся только когда квота точно
    исчерпана (предел и длительность известны).
- **Сомнения.** (1) Если пределы нельзя прочитать, а квота правда кончилась, каждая следующая запись тратит
  запрос и получает неясный отказ вместо мгновенного «квота исчерпана». (2) `PREMIUM_CURRENTLY_UNAVAILABLE`
  как остановка `connection` — выбор без живой проверки.

### Итог чата 4 (часть А: без живой проверки и PR)

- **Сделано.** Скилл `telegram-digest` 1.8 (раздел «Расшифровка»: п. 5 про ручной повтор `pending` убран;
  продолжение по `next_call`, `retry_after`, `stopped_reason` включая `connection`, `partial_text`,
  `truncated`, окончательные `error` по записям, неясный отказ «длинная или квота» без утверждения про квоту,
  `deactivated` без «войти заново»); zip пересобран (`telegram-digest-skill-1.8.zip`, 1.7 удалён), хеш 1.8 —
  `10f613a70087dcd56f17b5aa8dde2f7b2cf512a660f254c7e6c0474e92c45a3d` в `SKILL_VERSIONS`.
  `TECHNICAL.md`: описание `transcribe_voice_messages` (слот на посылку, раунды, ожидание события, бюджет,
  `rate_limit`/`flood_wait`/`connection`, `pending`, ошибки по записи, отсечка длинных, `truncated`, формат ответа,
  проверка 17.12.2026), `check_transcription_access`, абзац про пробу автомата FloodGate (Р-19); раздел папок (Р-18)
  сверен — актуален. `README.md`: строка про Premium (Р-13). Версия 0.10.0 в `pyproject.toml` и `__init__.py`.
  `CHANGELOG.md`: запись 0.10.0 и дополнения «Что умеет сейчас».
- **Проверено.** Полный прогон `.venv/bin/python -m pytest` — 710 passed, 2 skipped; `build_zip.py` даёт тот же zip
  (`git status` чист по `.claude/skills` после повторной сборки); `TranscribeAudioRequest` в `server.py` — только через
  `_send_transcribe_request`; пин — только новый SHA.
- **Осталось:** итоговое ревью фазы, живая проверка (Р-17, «ок» владельца есть), PR в `main`, «Итог реализации», статус в `PLAN.md`.

#### Доработка по итоговому ревью фазы (Р-24)

- `AuthKeyNotFound` — временный сбой (сессия не стирается; в расшифровке `connection`); длительность 0 — неизвестна;
  сторожа на `_get_floodgate_enabled`, `_floodgate`, `_FOLDER_UPDATES`, имена `runner`; `CHANGELOG.md` — строки про
  истории, комментарии к постам и `download_story`; комментарий о пине в `pyproject.toml`. Обоснования — Р-24.
- Доработка по ревью `13d55d6`: понятный текст с командой перелогина для `AuthKeyNotFound` (посреди вызова и при
  подключении; вид `transient`, сессия не стирается); тесты и исправление дефекта стирания сессии при одном аккаунте
  (сетевой сбой подключения, `SessionLockError`; был с v0.6.0) — Р-24 п. 4–5.

#### Живая проверка (20.12.2026, Р-17)

Код ветки (`97e8eba`, версия 0.10.0) поставлен в установку сервера на машине владельца вместо релизной 0.8.0;
Telethon там 1.46 (тесты шли на 1.45; внутренние имена `_call`, `rpc_errors_dict`, `AuthKeyNotFound`,
`BadMessageError` сверены — на месте). Аккаунт Premium, клиент — Claude Code.

- `check_transcription_access`: новый `note` про Premium (Р-13).
- 10 голосовых и кружков одного чата (22–89 с; уже расшифровывались раньше) + повтор id + текстовое сообщение,
  один вызов: `complete: true`, все тексты целые, дубль схлопнут, у текстового — `error`. 33 с: десятый запрос
  ждал слот категории `transcribe` (9/32 с) — так задумано. Те же 5 сообщений повторно — 1,4 с.
- 5 свежих голосовых другого чата (8, 105, 146, 204, 462 с), один вызов: `complete: true` за 37,8 с, ни одного
  `pending`, все тексты заканчиваются законченной мыслью, включая запись 7 мин 42 с (~1000 слов) — ожидание
  `UpdateTranscribedAudio` при ленивом подключении работает, обрезки хвоста нет.
- Фильтр папок не проверялся: `TELEGRAM_ALLOWED_FOLDERS` у владельца не задан.
- Не воспроизводились вживую: FloodWait, обрыв связи, бесплатный аккаунт и его квота, `AuthKeyNotFound` —
  покрыты только тестами.
