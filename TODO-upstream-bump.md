# TODO: пересылка с расписанием и обновление апстрима

Статус: не начат (план записан 2026-12-12). Код не менялся.

Цель: при пересылке можно скрыть подпись и сделать сообщение отложенным; у нас
появляется замена медиа в отправленном сообщении и остальные полезные новинки
апстрима. Апстрим сейчас закреплён на v3.3.5 (`208d067`, 2026-11-06); на момент
записи свежий — v3.5.11 (`9b55c78`, 639 коммитов сверху).

Этапы идут по порядку: A → B → C → D → E.

## Этап A. PR в апстрим: `drop_media_captions` и `schedule_date` при пересылке

Статус: PR открыт — https://github.com/chigwell/telegram-mcp/pull/617 (ветка
`feat/forward-captions-schedule` в форке `agroznykh/telegram-mcp`), ждёт ревью.

Сейчас у `forward_message` и `forward_messages` есть `drop_author` (скрыть
отправителя), `silent`, `send_as`, `topic_id`. Нет `drop_media_captions` (скрыть
подпись) и `schedule_date` (отложенная отправка) — ни у нас, ни в свежем апстриме.
Протокол их поддерживает: в `ForwardMessagesRequest` (Telethon 1.45) есть оба поля.

- Форк `chigwell/telegram-mcp`, ветка, PR. Коммиты и описание — на английском.
- Оба параметра — в `forward_message`, `forward_messages` и общую
  `_forward_with_options` (`telegram_mcp/tools/messages.py`); их наличие включает
  путь через `ForwardMessagesRequest`, как сейчас `drop_author`.
- Дата — тем же разбором, что у `send_scheduled_message` (`parse_schedule_date`).
- Тесты в стиле апстрима; описание параметров в docstring.
- Дождаться слияния и релиза апстрима с этим PR — от него зависит этап B.

## Этап B. Обновление апстрима до релиза с PR

Статус: сделано на v3.5.11 (`9b55c78`, ещё без PR из этапа A) в ветке
`upstream-3.5.11`. Когда выйдет релиз апстрима с PR — только поменять SHA и
прогнать тесты. Найденное ниже исправлено; блокировки сессий кода не требуют
(файлы блокировок переехали из временной папки в папку пользователя, при
`shared` на одной машине это ничего не меняет — после обновления перезапустить
клиентов). Дополнительно видим `get_messages_after_batch` (чтение истории
нескольких чатов после заданных id, только чтение).

Найдено при пробной сборке на v3.5.11 (тесты целиком не прогонялись):

- `with_account` апстрима получил параметр `returns_chat_data` — наша замена в
  `accounts.py` падает при импорте. Принять параметр.
- Новые модули `telegram_mcp.tools.stats` и `communities` — добавить в список
  модулей, где подменяется `log_and_format_error` (`server.py`).
- Режим `none+tool,tool` в `TELEGRAM_EXPOSED_TOOLS` — научить
  `config.download_media_enabled()` его понимать, иначе при `none+download_media`
  папка загрузок не настроится.
- Блокировки сессий изменились несовместимо (`feat(sessions)!`) — проверить наш
  `TELEGRAM_SESSION_LOCK=shared`.
- **FloodGate — оставляем включённым** (решение владельца 2026-12-12). Апстрим добавил локальный ограничитель частоты запросов
  (`TELEGRAM_FLOODGATE`, по умолчанию включён): он встроен в апстримный
  `with_account` и в `_CURRENT_ACCOUNT`. Наша замена `with_account` его обходит —
  защита от бана за частые запросы у нас молча не заработает. Встроить её в
  `accounts.with_account` (или вызывать апстримный декоратор внутри нашего).
- **Зависание тестов** — это FloodGate: между тестами счётчики не сбрасываются, и
  вызовы ждут ~60 секунд (`test_account_selection`, `test_lazy_connect`,
  `test_lost_account`, `test_installer_accounts`, `test_rich_buttons`). Нужна
  фикстура сброса, как `_reset_floodgate` в `tests/conftest.py` апстрима.
- `tests/test_upstream_surface.py` и `_HIDDEN_UPSTREAM_TOOLS` — по решениям этапа C.

## Этап C. Какие новые инструменты показывать

- Показывать (только чтение): `search_public_posts`, `list_calls`,
  `list_communities`, `get_community_chats`, `get_channel_stats`,
  `get_message_stats`, `resolve_phone`.
- `edit_message_media` — там же, где `edit_message` (изменяющий).
- Скрыть `view_video`: нужен `ffmpeg` на машине пользователя, звук расшифровывает
  движком апстрима в обход нашей проверки квоты (инвариант 4).
- Скрыть `prepare_upload`: работает только с HTTP-транспортом, у нас stdio.
- `export_chat_history` — как `download_media` (решение владельца 2026-12-12):
  в режиме по умолчанию его нет, включается только вручную, например
  `read-only+download_media,export_chat_history`; установщики значение не трогают.
  Причина та же: путь к файлу выбирает ассистент, возможна перезапись, а
  установщик заранее одобряет вызовы. Пишет только в разрешённые папки — значит,
  `download_media_enabled()` (настройка папок) должен срабатывать и на него.
  Отразить в `README.md`, `SECURITY.md`, `TECHNICAL.md`, инварианте 1 `CLAUDE.md`.

## Этап D. Скилл `telegram-digest`

Статус: скилл 1.6 в PR #29 — всё ниже, кроме пересылки с `drop_media_captions` и
`schedule_date` (их ещё нет в закреплённом апстриме — добавить вместе с новым SHA).

- «Кто ждёт моего ответа» — `list_chats(include_last_message=true)` одним
  вызовом вместо `get_history(limit=1)` на каждый чат (признак `out` приходит не
  всегда — где его нет, дочитать чат).
- Сообщение по ссылке или старое сообщение из ответа — `get_messages(message_ids=…)`.
- Темы форумов — `topic_id` в `get_messages`/`list_messages`/`search_messages`.
- `export_chat_history` — если по этапу C он доступен.
- Пересылка с `drop_media_captions` и `schedule_date` — в разделе отправки.
- FloodGate: ответ `Rate limit exceeded (FloodGate)` или `(FloodWait)` — это не
  ошибка, а «подожди». Выждать названное число секунд и повторить тот же вызов, не
  сразу и не в цикле; субагентам передать то же правило. Если ожидание долгое —
  сказать пользователю, а не молча ждать.

## Этап E. Документация и релиз

Статус: 0.7.0 — CHANGELOG и версия в PR #29, тег после слияния. После релиза апстрима
с PR из этапа A — ещё один релиз: новый SHA, строка в скилле про пересылку, CHANGELOG.

- `CHANGELOG.md`, «Что умеет сейчас», `README.md`, `TECHNICAL.md`, `SECURITY.md`
  (если меняется режим по умолчанию).
- Версия в `pyproject.toml` и `__init__.py`, тег.
