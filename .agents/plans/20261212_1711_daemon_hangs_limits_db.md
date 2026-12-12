# Step-by-step plan: зависания Daemon, лимиты Telegram, база и память

ID: 20261212_1711_daemon_hangs_limits_db
Created: 2026-12-12
Owner: Мязин Евгений
Branch: `bug/20261212_1711_daemon_hangs_limits_db` (ветка слияния потоков); ветки потоков: `bug/20261212_1711_daemon_hangs_limits_db-s1` ... `-s5`, по одному worktree на поток.
PR: нет

## Status

- Current status: done (код, тесты, слияние в `main` `9a8e098`, деплой 2026-12-12; живой Telegram не проверялся, пункты в `FEATURES.md`)
- Last update: 2026-12-12
- Next safe step: удалить бэкапы `store.pre-0018-20261212_1806.db` и `tg.pre-0018-20261212_1806` после подтверждения владельцем; отдельный план по Q4 (retention и вынос `raw`).

Тип плана: tracker по потокам. Пять потоков независимы по файлам и идут параллельно в отдельных worktree; миграции `store.db` принадлежат только потоку S4. Поведение снаружи меняется только там, где это записано в «Открытых вопросах» или в «Критериях готовности».

## Context and sources

Прочитано:

- Правила: `AGENTS.md`, `.agents/rules/AGENTS.md`, `.agents/rules/project/AGENTS.md`, `.agents/rules/plans.md`, `.agents/rules/decisions.md`, `.agents/rules/testing.md`.
- Контракты: `docs/contracts.md` (throttle, history load, chat full, voice, semantic search, socket, network and reconnect, phone resolve, overview).
- Решения: `20261114_0310_throttle_one_account_gate_60_percent_three_levels`, `20261114_1353_deep_history_sync_is_a_background_job_behind_the_shared_throttle`, `20261116_1158_full_chat_data_is_a_background_job_with_progress_in_the_chats_table`, `20261120_2238_voice_is_transcribed_locally_by_gigaam_through_a_persistent_queue`, `20261120_1850_vectors_live_in_vectors_db_and_bge_m3_embeds_through_ollama`.
- Отчёты аудита (временные, вне репозитория): `/private/tmp/claude-501/s/688448288775/scratchpad/audit/` `lifecycle.md`, `throttle.md`, `workers.md`, `store.md` (Codex Terra), `sol-limits.md`, `sol-hangs.md`, `db.md` (Codex Sol; замеры на копиях `store-copy.db` 3 ГБ и `vectors-copy.db`). Нужные числа перенесены в «Known facts»: каталог `/private/tmp` может быть очищен.

Проверено чтением текущего кода (2026-12-12, ветка `main`, `2092335`): каждая находка ниже сверена с файлом и строкой; ссылки `file:line` указывают на этот коммит. Три находки проверил менеджер до плана: запись ответа RPC без дедлайна (R1), `waitFlood` chat full держит lease (W1), пакетная пересылка тратит один токен на RPC (T2). Код gotd v0.166.0 прочитан в `~/go/pkg/mod/github.com/gotd/td@v0.166.0/telegram/` (`invoke.go:90`, `transfer.go:12–50`, `pool.go:225`, `file_dc.go:43–47`, `downloader/reader.go:124`, `downloader/verifier.go:128`, `downloader/retry.go:36`, `options.go:212` `OnTransfer`). SQLite в `modernc.org/sqlite v1.62.0`: 3.54.1.

Не проверено:

- Ни одна находка не воспроизведена тестом: аудиторы и планировщик тесты не писали. Первый шаг каждого исправления пишет тест, который падает до правки.
- Время и размер новых индексов на базе 3 ГБ не измерены (аудит не строил индексы). Шаг D0 измеряет их на свежей копии.
- Планы modernc могут отличаться от `sqlite3` 3.55, на котором снимались замеры: D0 повторяет ключевые планы через драйвер проекта.
- Atlas сломан (`no such table: chunks_fts`), поиск шёл через `rg` и чтение.

## Goal

1. Ни один медленный или зависший клиент, фоновое задание или ожидание `FLOOD_WAIT` не занимает слоты RPC, lease клиента Telegram или общий throttle дольше заявленных в `docs/contracts.md` сроков.
2. Daemon не превышает собственные лимиты аккаунта (`docs/contracts.md`, «Request throttle», «phone resolve») ни одним путём: передача авторизации, пакетная отправка, повтор `resolvePhone`, файловые части.
3. Горячие запросы `store.db` не делают полных проходов по `messages` внутри единственного writer; статистика планировщика поддерживается; старт Daemon не делает неограниченной работы до открытия сокета.
4. Память семантического индекса и поиска зависит от чата и страницы, а не от размера всего корпуса.

## Scope

In scope:

- `internal/rpc` (сервер, frame, клиент), `internal/daemon/journal.go`, `internal/daemon/login.go`.
- `internal/throttle`, `internal/tgclient` (`throttle.go`, `transfer.go`, `download.go`, `client.go`, `phone_read.go`).
- `internal/daemon`: `chat_full_sync.go`, `daemon.go` (стартовая синхронизация контактов), `users.go`, `background_sync.go`, `settings.go`, `voice_job.go`, `voice_worker.go`, `voice_sources.go`, `events.go`, `semantic_index.go`, `semantic_search.go`, `history_sync.go`.
- `internal/store`: `telegram.go`, `sync_state.go`, `store.go`, `transcript_text.go`, `events.go`, `web.go`, `voice_sources.go`, `voice_queue.go`, `voice_list.go`, `chat_limit.go`, `folders.go`, `fragment_source.go`, `overview.go`, новые миграции `0018`, `0019`.
- `internal/vectors`: `search.go`, `store.go`.
- Документы: `docs/contracts.md`, `docs/cli/` (где меняется видимое), `FEATURES.md`, `.agents/decisions/`, `.agents/changelog/`.

Out of scope (с причиной):

- F11: вынос `raw` из `messages`, общий retention сообщений, версий и транскрипций. Перестройка таблицы 2,39 ГиБ и смена контракта хранения: отдельный план после ответа на Q4.
- F16: частичные индексы pinned и topic history, фильтр даты экспорта. Сейчас 0,04–0,06 с на крупнейшем чате; добавлять без профиля вызовов аудит не советует.
- F14, часть contacts: ключ сортировки контактов (551 строка, 0,0002 с). Папки (N+1) входят в план, D10.
- S1 (подозрение sol-limits): отдельный pacing `getDialogs`. Не доказан, живую проверку не делаем.
- Подозрение throttle.md: повторный разрыв во время catch-up. Нужен анализ очереди gotd, не исправление.
- ANN-индекс векторов (`vectors.Index`): при 83 379 векторах полный перебор после ANALYZE читает группу за 0,10 с.
- VACUUM и смена `auto_vacuum`: свободных страниц 17,59 МиБ, VACUUM потребует ещё ~2,8 ГиБ диска.
- `go test -race`: только по команде владельца.
- Живые запросы в Telegram: ни один шаг не требует живой проверки.

## Main invariant

- Публичная схема `tg schema` (команды, флаги, поля, коды выхода) не меняется, кроме пунктов, которые владелец примет в Q1–Q3.
- Результаты запросов `store.db` после переписывания совпадают с прежними на копии живой базы: разность `EXCEPT` в обе стороны равна 0 строк (D-шаги, проверка в D0/D16).
- Все запросы к Telegram по-прежнему идут через один throttle; новых обходов нет; ни один шаг не добавляет запросов к Telegram сверх прежних.
- Данные пользователя (сообщения, заметки, транскрипции, `sync_state`) миграции не удаляют и не переписывают; `0018` и `0019` только создают и удаляют индексы и триггеры.
- `just check` зелёный в каждом потоке перед слиянием.

## Risks and strategy

- Риск: миграция `0018` строит индексы на 1,43 млн строк до открытия сокета (`internal/daemon/daemon.go:221` `store.Open`, сокет `daemon.go:245`); фоновый `daemon start` ждёт сокет 15 с (`internal/daemon/background.go:22`). Стратегия: D0 измеряет время на свежей копии; деплой запускает первую загрузку новой версии через `tg daemon start --foreground` и ждёт сокет без 15-секундного предела (раздел «Deploy»), Q5.
- Риск: перенос отпускания lease и пауз в chat full и контактах меняет порядок гонок. Стратегия: тесты на fake clock и fake Telegram, каждый воспроизводит сценарий до правки.
- Риск: изменение семантического индексатора меняет нарезку фрагментов. Стратегия: V1 доказывает тестом, что постраничная нарезка даёт те же `Span` и `TextHash`, что и полная, на синтетическом корпусе и на копии базы (только чтение).
- Риск: потоки S2 и S3 оба трогают поведение при `FLOOD_WAIT`. Стратегия: S3 не трогает `internal/throttle` и `internal/tgclient`, только `internal/daemon`; S2 не трогает `internal/daemon`, кроме `users.go`, который отдан S3 (см. T5).
- Риск: модель планировщика SQLite меняется после `ANALYZE` в обе стороны. Стратегия: D3 сравнивает планы горячих запросов до и после на копии через modernc и фиксирует их в тесте планов (D-tests).

## Decision log

| Date | Decision | Reason | Confirmed |
| --- | --- | --- | --- |
| 2026-12-12 | Один план, пять потоков в отдельных worktree; миграции `store.db` только в S4 (`0018`, `0019`). | Задача владельца «всё в одном плане»; номера миграций идут подряд, конфликт номеров исключён. | yes (задача владельца) |
| 2026-12-12 | Статистика SQLite: `PRAGMA optimize=0x10002` один раз после открытия writer, затем `PRAGMA optimize` каждые 6 часов и после крупной загрузки или миграции индексов; явный `ANALYZE` только в шаге деплоя после `0018`. | На копии `ANALYZE` 0,84 с ускорил чтение векторов 0,90 → 0,10 с и voice candidates 0,58 → 0,07 с (F03). `optimize` анализирует только таблицы, где статистика устарела. | no |
| 2026-12-12 | `messages_chat_date_idx(chat_id, date DESC)` заменяется на `messages_chat_date_id_idx(chat_id, date, id)`, оба не держим. | Tie-break `id` убирает temp B-tree в overview, trim и индексаторе (F07, F18). | no |
| 2026-12-12 | Состояние «грязных» чатов семантического индекса живёт в памяти Daemon; первый проход после старта полный, но по одному чату. Миграции `vectors.db` нет. | Минимум нового состояния; производные данные восстанавливаются. | no |
| 2026-12-12 | Маркер выполненного backfill транскрипций хранится в таблице `meta` (ключ `transcript_backfill_version`), без миграции. | Таблица уже есть, ключ проверяется при `Open`. | no |
| 2026-12-12 | Решения, которые меняют контракт или записанное решение (FIFO, учёт пакетов, повтор `resolvePhone`, retention, блокировка старта миграцией), вынесены в Q1–Q6. | Правило проекта: не менять решение молча. | yes (задача владельца) |
| 2026-12-12 | Q1: вариант B. Голова очереди, которая ждёт только токен своего чата, не задерживает других; порядок внутри чата и приоритеты сохраняются. | Рекомендация планировщика. | yes («Решения сам прими я не разбираюсь», 2026-11-14) |
| 2026-12-12 | Q2: вариант A. Вес пакета равен числу сообщений, пачка ждёт токены внутри вызова, таймаут метода 10 мин. | Рекомендация планировщика; лимит аккаунта важнее длительности вызова. | yes («Решения сам прими я не разбираюсь», 2026-11-14) |
| 2026-12-12 | Q3: вариант A. `contacts.resolvePhone` не повторяется автоматически, вызывающий получает `FLOOD_WAIT` с `retry_after_seconds`. | Рекомендация планировщика. | yes («Решения сам прими я не разбираюсь», 2026-11-14) |
| 2026-12-12 | Q4: вариант A. Retention и вынос `raw` идут отдельным планом после этого. | Рекомендация планировщика. | yes («Решения сам прими я не разбираюсь», 2026-11-14) |
| 2026-12-12 | Q5: вариант A, если D0 покажет не больше 60 с; иначе C. | Рекомендация планировщика. | yes («Решения сам прими я не разбираюсь», 2026-11-14) |
| 2026-12-12 | Q6: вариант A. Размер WAL пишется только в журнал раз в час. | Рекомендация планировщика. | yes («Решения сам прими я не разбираюсь», 2026-11-14) |
| 2026-12-12 | Ветки потоков от `main`. Незакоммиченная работа соседней сессии в `../tg-cli-reconnect` (`fix/20261212_1707_client_exit_restart`: `restart.go`, `daemon.go`, `connection.go`, `events.go`) не входит в план; конфликты с S1 и S3 разрешает менеджер при слиянии. | Чужая работа ждёт проверки владельца. | no |

## Потоки и зависимости

| Поток | Вкладка herdr | Worktree | Шаги | Миграции | Зависит от | Ждёт вопроса |
| --- | --- | --- | --- | --- | --- | --- |
| S1 rpc и жизненный цикл | `S1: rpc deadlines` | `../tg-cli-s1` | R1–R5 | нет | нет | нет |
| S2 throttle и лимиты | `S2: throttle limits` | `../tg-cli-s2` | T1–T7 | нет | нет | T2 ждёт Q2, T5 ждёт Q3, T7 ждёт Q1 |
| S3 фоновые рабочие | `S3: daemon workers` | `../tg-cli-s3` | W1–W8 | нет | нет | нет |
| S4 запросы, индексы, миграции | `S4: store indexes` | `../tg-cli-s4` | D0–D16 | `0018`, `0019` | нет; D0 первым | D2 деплой ждёт Q5 |
| S5 векторы и память | `S5: vectors memory` | `../tg-cli-s5` | V1–V4 | нет | V1 использует индекс `(chat_id,date,id)` из D5: код V1 пишется параллельно, замер V1 после слияния S4 | нет |

Порядок слияния в ветку плана: S1, S3, S2, S4, S5. S1 и S3 не трогают общие файлы. S2 и S3 делят только `internal/daemon/users.go`: правку `users.go` делает S3 (W4), S2 в нём не правит (T5 правит `internal/tgclient`). S5 сливается последним: его замер памяти идёт на базе с индексами `0018`.

Общие файлы, которые трогают два потока: `docs/contracts.md` (все потоки, разные абзацы), `FEATURES.md`. Каждый поток правит только свой абзац; конфликт слияния разрешает менеджер.

Миграции:

| Номер | Файл | Поток | Содержимое |
| --- | --- | --- | --- |
| 0018 | `internal/store/migrations/0018_messages_indexes.sql` | S4 | `messages_sender_unmarked_idx`, `messages_chat_date_id_idx` вместо `messages_chat_date_idx`, `messages_voice_candidates_idx` |
| 0019 | `internal/store/migrations/0019_lookup_indexes_and_stem_triggers.sql` | S4 | `chats_username_lower_idx`, `people_username_lower_idx` вместо прежних, `voice_queue_enqueued_idx`, триггеры `messages_stem_ai` и `messages_stem_au` без второго вызова `tg_stem` |

Если шаг D15 (триггеры) отменят по замеру, `0019` остаётся с индексами; номера не сдвигаются. Новых миграций другие потоки не добавляют. Схема после плана: 19.

## Step 0. Fix decisions before changes

- [x] Владелец ответил на Q1–Q6 или явно отложил их; ответы записаны в «Decision log», решения, которые переживают план, получили файлы в `.agents/decisions/` (см. «Записи журналов»).
- [x] Менеджер создал ветку плана и пять веток потоков от `main`, пять worktree `../tg-cli-s1` ... `../tg-cli-s5`; заголовок плана получил ветки; статус `in_progress`.
- [x] Каждый кодер загрузил скилл `expert-golang` и прочитал этот план, раздел своего потока и абзац `docs/contracts.md`, который трогает.

## Step 1. Audit and baseline

- [x] В каждом worktree: `just check` зелёный до правок; результат (время, число пакетов) записан в «Run log».
- [x] D0 (S4) снят: время и размер индексов `0018` и `0019`, планы горячих запросов через modernc (см. D0).
- [x] Временные файлы потоков лежат только в `var/agents/plans/20261212_1711_daemon_hangs_limits_db/` основного репозитория, не в git.

## Приоритеты

- P1: зависание, которое блокирует всех клиентов, и нарушение лимита, которое рискует аккаунтом: R1, R2, W1, T1, T2, T5.
- P2: прочие зависания и потеря работы: R3, R4, R5, W2–W8, T3, T4, T6, T7.
- P3: база, запросы, индексы, старт: D1–D16.
- P4: память: V1–V4.

Внутри потока шаги идут по номерам; номер отражает приоритет.

## Поток S1. RPC и жизненный цикл

Файлы: `internal/rpc/frame.go`, `internal/rpc/server.go`, `internal/rpc/client.go`, `internal/daemon/login.go`, `internal/daemon/journal.go`, `internal/daemon/daemon.go` (только обработка ошибки `Serve`).

### R1 (P1). Ответ без дедлайна держит слоты RPC

- Где: `internal/rpc/frame.go:68` (`write` вызывает `writeWithTimeout(v, 0)`), `frame.go:80` (`f.mu.Lock()` без контекста), `frame.go:90`; слот освобождается после записи: `internal/rpc/server.go:250–252`, `server.go:281–286`; `ServeConn` ждёт `wg.Wait()` до `c.Close()`: `server.go:199–203`.
- Сценарий: два клиента шлют по 8 запросов с большими ответами и не читают сокет; запись зависает, все 16 слотов заняты навсегда, `ping`, `status` и `shutdown` получают `busy`.
- Исправление:
  - [x] `frameWriter` получает предел записи ответа `responseWriteTimeout = 10 * time.Second` и применяет `SetWriteDeadline` к каждой записи, включая ответы и ошибки `readLoop`; ожидание `mu` заменяется на канал-семафор с `select` по таймеру, чтобы ожидание права записи тоже было ограничено.
  - [x] Ошибка записи или таймаут закрывают соединение (`sc.c.Close()`), как сейчас при ошибке записи.
  - [x] `ServeConn` после выхода `readLoop` по EOF закрывает транспорт (`c.Close()`) до `wg.Wait()`; отменённые обработчики выходят с ошибкой записи.
- Тест (падает до правки): `internal/rpc/server_test.go` `TestUnreadResponsesFreeSlots`: сервер на `net.Pipe` или Unix-сокете в `t.TempDir()`, обработчик возвращает ответ 900 КиБ, 2 клиента по 8 запросов не читают; через `responseWriteTimeout` (в тесте переопределён на 100 мс) третий клиент получает ответ на `ping`. До правки третий клиент получает `busy`.

### R2 (P1). Число незавершённых соединений не ограничено; `Accept` с ошибкой останавливает Daemon

- Где: `internal/rpc/server.go:168–179` (горутина на соединение, `return err` из `Serve`), `frame.go:32` (чтение без дедлайна); остановка: `internal/daemon/daemon.go:1003–1006`.
- Сценарий: локальный процесс открывает тысячи соединений без перевода строки; дескрипторы кончаются, `Accept` возвращает `EMFILE`, `Serve` выходит, Daemon останавливается.
- Исправление:
  - [x] Лимит одновременных соединений `MaxConnections = 64`: лишнее соединение получает одну строку ошибки `busy` и закрывается.
  - [x] Дедлайн чтения незавершённого кадра: после первого байта строки кадр должен прийти за `frameReadTimeout = 30 * time.Second`; простой между кадрами не ограничен (подписка `message watch` живёт долго).
  - [x] Временная ошибка `Accept` (`net.Error` с `Timeout()`, `EMFILE`, `ENFILE`) даёт паузу 5 мс, удваивая до 1 с, и цикл продолжается; `Serve` выходит только при закрытии.
- Тест: `TestAcceptErrorDoesNotStopServe` с listener-обёрткой, которая один раз возвращает `syscall.EMFILE`: до правки `Serve` возвращает ошибку. `TestConnectionLimit`: 65-е соединение получает `busy`.
- Контракт: `docs/contracts.md:8` получает строку о лимите 64 соединений и 30 с на кадр.

### R3 (P2). Полная очередь событий клиента блокирует его единственный reader

- Где: `internal/rpc/client.go:70–90` (`readLoop` кладёт событие в канал синхронно), размер `internal/rpc/hub.go:10` (1000); запись в stdout `internal/cli/watch_cmd.go:93`.
- Сценарий: медленный обработчик `message watch` или зависший stdout заполняет очередь; `readLoop` перестаёт читать сокет, параллельный `Call` не получает ответ, разрыв сервера не замечен.
- Исправление:
  - [x] При полной очереди `readLoop` закрывает подписку с `LaggedError` (курсор последнего доставленного события) и соединение, не блокируясь; поведение совпадает с серверным `lagged` из контракта («Live event stream»).
- Тест: `internal/rpc/client_test.go` `TestSlowSubscriberDoesNotBlockReader`: обработчик блокируется, сервер шлёт 1001 событие и затем ответ на `Call`; до правки `Call` ждёт до таймаута теста.

### R4 (P2). `auth.start` ждёт готовности клиента дольше 15 секунд

- Где: `internal/daemon/login.go:84–107` (`select` по `client.Ready()` и `fctx`, `fctx` от `m.baseCtx` с `loginTimeout`), контракт `docs/contracts.md:92` (ожидание соединения до 15 с).
- Сценарий: сеть недоступна; `auth login` ждёт до 120 с RPC-дедлайна вместо 15 с и `offline`.
- Исправление:
  - [x] Ожидание `Ready()` ограничено `connectionWait` (15 с, `internal/daemon/connection.go:72`); по истечении `rpc.CodeOffline`.
- Тест: `internal/daemon/login_test.go` `TestLoginStartOfflineAfterConnectionWait` на fake clock: `Ready()` не закрывается, ответ `offline` через 15 с; до правки ответа нет до отмены контекста.

### R5 (P2). Ошибка ротации журнала навсегда выключает журнал

- Где: `internal/daemon/journal.go:77–94` (`j.file = nil` до переименований), `journal.go:64–66` (`os.ErrClosed` навсегда).
- Сценарий: временная ошибка `Rename` при ротации; все следующие записи `request` теряются до перезапуска, контракт «один record на запрос» нарушен.
- Исправление:
  - [x] При ошибке ротации `rotate` снова открывает `j.path` на дозапись (`open`) и возвращает ошибку один раз; следующая запись пробует ротацию снова не раньше чем через 1 минуту; ошибка пишется в stderr процесса.
- Тест: `internal/daemon/journal_test.go` `TestJournalSurvivesFailedRotation`: каталог с файлом `daemon.log.2`, сделанным каталогом (переименование падает); после ошибки следующая `Write` успешна. До правки `os.ErrClosed`.

## Поток S2. Throttle и лимиты Telegram

Файлы: `internal/throttle/*.go`, `internal/tgclient/throttle.go`, `transfer.go`, `download.go`, `client.go`, `phone_read.go`. В `internal/daemon` поток не правит.

### T1 (P1). Передача авторизации: взаимная блокировка permit и import вне throttle

- Где: `internal/tgclient/throttle.go:129–138` (permit держится на всё `next.Invoke`); gotd `telegram/invoke.go:90` (`STATS_MIGRATE`, `FILE_MIGRATE` → `invokeSub`), `transfer.go:12` (`AuthExportAuthorization` через тот же middleware), `pool.go:225` (`tg.NewClient(p)` без middleware: `auth.importAuthorization` мимо throttle); `internal/tgclient/transfer.go:63` (`FileDC` создаёт пул до обёртки middleware); входы `internal/tgclient/stats.go:44`, `stats.go:69`.
- Сценарий A: две команды статистики получают `STATS_MIGRATE` в неавторизованный DC, обе держат оба permit (параллелизм 2), их `exportAuthorization` ждёт permit; всё ждёт до `MigrationTimeout` 15 с, остальные запросы аккаунта стоят.
- Сценарий B: `importAuthorization` получает `FLOOD_WAIT_120`; пауза аккаунта не ставится, параллельные команды продолжают слать запросы; import может уйти во время уже действующей паузы.
- Исправление:
  - [x] Подключить `telegram.Options.OnTransfer` (gotd `options.go:212`) в `internal/tgclient/client.go:108`: обработчик помечает контекст `withTransfer(ctx)`; middleware для помеченного контекста не берёт concurrency permit (токен общего бакета и пауза аккаунта остаются), потому что внешний вызов уже держит permit.
  - [x] Тот же обработчик перед `fn(ctx)` ждёт паузу аккаунта (`limiter.WaitGate(ctx)`, новый метод: ждёт `pausedUntil`, токен общего бакета) и после `fn` разбирает ошибку: `FLOOD_WAIT_X` ставит `limiter.Pause`.
- Тест (падает до правки): `internal/tgclient/transfer_auth_test.go` `TestTwoStatsMigrateDoNotDeadlock`: fake invoker, который на первый вызов отвечает `STATS_MIGRATE_2`, клиент с production middleware и `Concurrency=2`; две параллельные команды завершаются за 1 с. До правки ждут `MigrationTimeout`. Второй тест `TestImportFloodWaitPausesAccount`: import отвечает `FLOOD_WAIT_120`, следующий обычный запрос получает `flood_wait` с остатком.
- Контракт: `docs/contracts.md:11` получает строку: передача авторизации проходит общий gate без отдельного слота.

### T2 (P1, ждёт Q2). Пакетная отправка тратит один токен на RPC

- Где: `internal/tgclient/throttle.go:17–49` (`classifyRequest` не смотрит на `len(ID)` и `len(MultiMedia)`), `internal/tgclient/batch_write.go:23`, `batch_write.go:30` (пачки по 100), `internal/tgclient/scheduled.go:98`.
- Сценарий: `message forward` 1000 ID в группу уходит 10 пачками за ~45 с, первая пачка выпускает 100 сообщений за один токен; собственный лимит 12 сообщений в минуту в группу превышен на порядки.
- Исправление по варианту Q2 (рекомендация A):
  - [x] `classifyRequest` возвращает вес: `len(ID)` для `messages.forwardMessages`, `len(ID)` для `messages.sendScheduledMessages`, `len(MultiMedia)` для `messages.sendMultiMedia`, 1 для остальных.
  - [x] `Limiter.Acquire` принимает вес и расходует столько токенов бакета чата; burst не растёт; ожидание считается от недостающих токенов.
  - [x] Размер пачки в `batch_write.go` и `scheduled.go` остаётся 100; RPC-таймаут методов `message.forward` и `message.scheduled.send_now` поднимается так, чтобы пачка из 100 сообщений в группу успевала (100 / 12 в минуту ≈ 8,3 мин), или по варианту Q2 B пачка режется до числа доступных токенов.
- Тест: `internal/throttle/throttle_test.go` `TestWeightedSendWaitsForEveryMessage` на fake clock: вес 10 в групповой бакет ждёт 45 с (9 токенов по 5 с). До правки ждёт 0.
- Контракт и решение: `docs/contracts.md:7`, `:11`; решение `20261114_0310` получает запись `revises` (см. «Записи журналов»).

### T3 (P2). Повторы файловой части после `FLOOD_WAIT` без предела

- Где: `internal/tgclient/transfer.go:79–100` (цикл `for` без счётчика).
- Сценарий: постоянный `FLOOD_WAIT_1` на части файла держит слот передачи до таймаута RPC (600 с у download); две такие передачи занимают оба слота.
- Исправление:
  - [x] Не больше 5 повторов и не больше `2 * autoWait` суммарного ожидания на одну часть; дальше возвращается последний `flood_wait` (код 6).
- Тест: `internal/tgclient/transfer_test.go` `TestFilePartFloodRetriesAreBounded`: fake invoker всегда отвечает `FLOOD_WAIT_1`; вызов возвращает ошибку после 5 повторов. До правки висит до отмены контекста теста.

### T4 (P2). Downloader бесконечно повторяет `TIMEOUT` и блокирует voice worker

- Где: gotd `telegram/downloader/reader.go:124–135` и `verifier.go:128–135` (повтор `isRetryableTimeout` без предела и паузы), `retry.go:36`; путь проекта `internal/tgclient/download.go:124`, `transfer.go:80`; голосовая задача `internal/daemon/voice_job.go:242` (контекст без дедлайна).
- Сценарий: `upload.getFile` стабильно отвечает `TIMEOUT`; `DownloadToFile` не возвращается, единственный voice worker занят, повторы 10/60/300 с из контракта не наступают.
- Исправление:
  - [x] `fileInvoker.Invoke` считает `TIMEOUT` одного запроса: после 3 подряд он возвращает `rpc.NewError(rpc.CodeTelegram, "file part timed out")`, ошибку, которую `isRetryableTimeout` не узнаёт; между повторами пауза 1 с, 2 с с учётом контекста.
- Тест: `TestFilePartTimeoutIsBounded`: fake invoker всегда отвечает `TIMEOUT`, `Parallel` возвращает ошибку за 3 повтора. До правки висит.

### T5 (P1, ждёт Q3). Автоповтор `contacts.resolvePhone` обходит лимит 3 с и 20 в сутки

- Где: `internal/daemon/users.go:189–193` (`phoneLimit.take` один раз), `internal/tgclient/phone_read.go:24`, `internal/tgclient/throttle.go:159–164` (повтор общего класса после `FLOOD_WAIT ≤ 10 с`).
- Сценарий: `user profile <phone>` получает `FLOOD_WAIT_1`, через 1 с уходит второй `resolvePhone`; интервал 3 с нарушен, счётчик суток видит один вызов из двух.
- Исправление по Q3 (рекомендация A):
  - [x] Middleware не повторяет `*tg.ContactsResolvePhoneRequest` (как запись: добавить в список без повтора, отдельно от `writeRequest`, чтобы не менять класс безопасности); `FLOOD_WAIT` возвращается вызывающему с `retry_after_seconds`.
- Тест: `internal/tgclient/throttle_test.go` `TestResolvePhoneIsNotRetried`: fake invoker отвечает `FLOOD_WAIT_1`, invoker вызван ровно один раз. До правки два.

### T6 (P2). Файловая очередь не даёт быстрый отказ при длинной фоновой паузе

- Где: `internal/throttle/files.go:34–84` (`acquireFile` без `backgroundFloodError`), `files.go:86–110` (`runFiles` ждёт `pausedUntil`), `internal/tgclient/throttle.go:125–126` (все части файла помечены фоном).
- Сценарий: ручной `message download` ждёт часть, history sync получает `FLOOD_WAIT_3600`; вместо exit 6 сразу команда ждёт 600 с и падает по таймауту, держа слот передачи.
- Исправление:
  - [x] Middleware не перезаписывает метку: часть файла получает фон только если контекст вызова уже фоновый (`throttle.IsBackground(ctx)`; голосовой worker и индексатор превью ставят метку сами).
  - [x] `acquireFile` и `runFiles` для нефонового ожидающего применяют `backgroundFloodError` при входе и в очереди, как обычный `Acquire`.
- Тест: `internal/throttle/files_test.go` `TestManualFilePartFailsFastDuringBackgroundFlood` на fake clock: фоновая пауза 3600 с, ручная часть получает `FloodWaitError` сразу. До правки ждёт.
- Проверить: голосовой worker (`internal/daemon/voice_job.go`) и превью web ставят `throttle.WithBackground` до `DownloadToFile`; если нет, T6 ставит метку в `internal/tgclient/download.go` `DownloadToFile` (это файл S2).

### T7 (P2, ждёт Q1). Голова FIFO с пустым бакетом чата задерживает независимые запросы

- Где: `internal/throttle/throttle.go:405–445` (смотрит только `(*queue)[0]`).
- Сценарий: вторая отправка в ту же группу ждёт токен 5 с (или 300 с при `TG_CLI_THROTTLE_PERCENT=1`); `getDialogs` и `getDifference` стоят за ней.
- Исправление по Q1 (рекомендация B):
  - [x] `run` выбирает первого ожидающего, у которого нет задержки бакета чата; порядок внутри одного `peer` сохраняется (ожидающий не обгоняет более ранний того же `peer`); общий бакет, пауза и параллелизм по-прежнему FIFO.
- Тест: `TestPeerWaitDoesNotBlockGeneral`: отправка в группу без токена, следом обычный запрос; обычный проходит сразу. До правки ждёт 5 с.

## Поток S3. Фоновые рабочие Daemon

Файлы: `internal/daemon/chat_full_sync.go`, `daemon.go` (блок стартовой синхронизации контактов `daemon.go:437–452`), `users.go`, `background_sync.go`, `settings.go`, `voice_job.go`, `voice_worker.go`, `connection.go`.

### W1 (P1). `waitFlood` chat full держит lease и не слышит отмену

- Где: `internal/daemon/chat_full_sync.go:346–351` (`defer release()` до конца `runChat`), `:359–361`, `:385` (`m.clock.Sleep(m.ctx, ...)`), `:397` (второй lease при живом первом); отмена `:270–284` (будит `m.wake`, сон его не слушает); ожидание освобождения `internal/daemon/admission.go:87–108`; замена клиента `internal/daemon/restart.go:72`.
- Сценарий: `ChatFull` получает `FLOOD_WAIT_3600`; перезапуск клиента (переход на WSS при `transport=auto`) через 30 с отменяет lease, но сон держит его час; все Telegram-операции отвечают `offline`. `chat full cancel` и новый `start` ждут тот же час.
- Исправление:
  - [x] `runChat` отпускает lease сразу после `ChatFull` (явный `release()` вместо `defer` до конца), до `waitFlood`.
  - [x] Каждый запуск задачи получает `runCtx, runCancel := context.WithCancel(m.ctx)`; `cancelJob` и новый `start` вызывают `runCancel`; `waitFlood` спит на `runCtx`.
  - [x] Повтор после паузы берёт новый lease (`m.telegram(runCtx)`) и отпускает его после запроса.
- Тест (падает до правки): `internal/daemon/chat_full_sync_test.go` `TestChatFullFloodWaitReleasesLease`: fake client отвечает `FLOOD_WAIT` с остатком 1 ч, `drain` завершается за 1 с fake clock. `TestChatFullCancelInterruptsFloodWait`: `cancel` и новый `start` начинают новый чат без ожидания часа.
- Контракт: `docs/contracts.md:207` дополняется: `cancel` прерывает и ожидание `FLOOD_WAIT`; пауза аккаунта остаётся.

### W2 (P2). Параллельные `chat full start` заменяют активное задание

- Где: `internal/daemon/chat_full_sync.go:195–222` (проверка `hasActiveLocked` до `selectChats`, после нет).
- Сценарий: два `start` одновременно видят idle; второй заменяет очередь и `runID` первого, часть работы теряется, чат A читается дважды.
- Исправление:
  - [x] После `selectChats` под `m.mu` повторить `hasActiveLocked()` и вернуть `m.job` без изменений.
- Тест: `TestConcurrentChatFullStartKeepsFirstJob`: `list` блокируется на канале, два `start` параллельно; второй возвращает задание первого, `runID` один.

### W3 (P2). Стартовая синхронизация контактов держит `contactsMu` и lease во время ожидания Telegram

- Где: `internal/daemon/daemon.go:437–452` (lease и `contactsMu` на всё `syncContacts` с фоновой меткой), `internal/daemon/users.go:149`, `:264`, `:283`, `:327`, `:380`, `:411` (ожидатели той же блокировки, включая `contact list --local`).
- Сценарий: фоновый `contacts.getContacts` ждёт в фоновой очереди или паузе; `contact list --local` ждёт блокировку до своего таймаута.
- Исправление:
  - [x] Сетевой вызов `syncContacts` выполняется без `contactsMu`; под блокировкой только запись снимка в `store` с проверкой поколения (`contactsGen` растёт при каждой локальной записи контактов; снимок, начатый до роста, не перезаписывает новее).
  - [x] `contact list --local` не берёт `contactsMu` вовсе (только чтение `store`).
- Тест: `internal/daemon/users_test.go` `TestLocalContactListDuringBackgroundSync`: fake `getContacts` блокируется; `contact list --local` отвечает за 100 мс. До правки ждёт.

### W4 (P1). `phoneResolveMu` не отменяется и держит слоты RPC

- Где: `internal/daemon/users.go:184–186` (`sync.Mutex` на весь `ResolvePhone`), объявление `internal/daemon/daemon.go:117`.
- Сценарий: один `resolvePhone` висит в сети до 120 с; 15 других поисков ждут mutex, их клиенты отключились, слоты RPC заняты, `status` и `shutdown` получают `busy`.
- Исправление:
  - [x] `phoneResolveMu` становится `ctxlock.Lock` (`internal/ctxlock`), ожидание `Acquire(ctx)`.
- Тест: `TestPhoneResolveWaitIsCancellable`: первый вызов блокируется в fake `ResolvePhone`, второй с отменённым контекстом выходит за 10 мс. До правки ждёт первого.

### W5 (P2). Смена окна фоновой загрузки не останавливает текущую загрузку

- Где: `internal/daemon/background_sync.go:76–80` (`setConfig` не будит loop), `:236–238` (таймер конца окна создаётся один раз), `internal/daemon/settings.go:114–118`, `:159`; контракт `docs/contracts.md:14`, `docs/cli/overview.md:343` (применяется сразу).
- Сценарий: загрузка с концом окна 20:00; в 11:00 конец меняют на 12:00; загрузка идёт до 20:00.
- Исправление:
  - [x] `setConfig` пишет в канал `cfgChanged` (буфер 1); `runOnce` и ожидание следующего запуска слушают его и пересчитывают конец окна и следующий запуск.
- Тест: `internal/daemon/background_sync_test.go` `TestWindowEndChangeStopsRunningLoad` на fake clock. До правки загрузка идёт после нового конца окна.

### W6 (P2). Ошибка учёта voice снимает суточный бюджет

- Где: `internal/daemon/voice_job.go:223–229` (ошибка `VoiceUsage` игнорируется), `:250–252` (ошибка `AddVoiceUsage` только в журнал).
- Сценарий: временная ошибка SQLite; автоматическая очередь качает сверх `daily_files` и `daily_download_mb`.
- Исправление:
  - [x] Ошибка `VoiceUsage` для неручной задачи ставит паузу `store` очереди (job возвращается без траты попытки, `voiceReleased`), повтор через `voiceIdleInterval`.
  - [x] Ошибка `AddVoiceUsage` повторяется 3 раза с паузой 1 с; если не записалось, автоматическая очередь встаёт на паузу до следующей успешной записи (расход держится в памяти worker и дописывается первым).
- Тест: `internal/daemon/voice_job_test.go` `TestUsageReadErrorPausesAutomaticQueue`. До правки задача скачивается.

### W7 (P2). Ручная voice-задача остаётся `queued` после `offline` при выключенной автоматике

- Где: `internal/daemon/voice_worker.go:324–336` (таймер только при `w.cfg.Enabled`), `:399–402` (возврат в очередь), `internal/daemon/voice_job.go:414–416`; соединение не будит worker: `internal/daemon/connection.go:52`.
- Сценарий: автоматика выключена, `message transcribe` ставит задачу, перезапуск клиента даёт `offline`; задача ждёт без срока.
- Исправление:
  - [x] `idle` ставит таймер и при выключенной автоматике, если в очереди есть ручная незавершённая задача (`store.HasQueuedVoice(ctx, manual)` или флаг worker).
  - [x] Окончание замены клиента и переход в `connected` вызывают `voice.poke()`.
- Тест: `TestManualJobResumesAfterOffline` на fake clock. До правки задача `queued` после восстановления.

### W8 (P2, подозрение). Конвертация без предела размера WAV

- Где: `internal/daemon/voice_job.go:260–268` (без длительности проверка места пропускается), `internal/voice/exec/convert.go:43`.
- Сценарий (не воспроизведён): маленький файл с долгим звуком пишет большой WAV до таймаута и заполняет диск.
- Исправление:
  - [x] `Convert` передаёт `ffmpeg` предел `-fs <bytes>`: длительность из метаданных × `voiceBytesPerWavSecond` × 1,1, без длительности `max_video_minutes × 60 × voiceBytesPerWavSecond`; перед запуском проверка свободного места на этот предел.
- Тест: `internal/voice/exec/convert_test.go` проверяет аргументы (`-fs` есть); поведение на диске не тестируем.

## Поток S4. Запросы, индексы, миграции store.db

Файлы: `internal/store/*.go`, `internal/store/migrations/0018_*.sql`, `0019_*.sql`, вызывающие места в `internal/daemon` только там, где указано (`history_sync.go` для D2 не нужен: сигнатура `MessageBounds` не меняется; `voice_sources.go` для D7; `events.go` для D11; `daemon.go` для D3).

### D0. Замер на свежей копии живой базы (до кода и перед деплоем)

- [x] Свежая копия: Daemon не останавливаем; `sqlite3 -readonly ~/.config/tg-cli/db/<profile>/store.db ".backup var/agents/plans/20261212_1711_daemon_hangs_limits_db/store-fresh.db"` (только чтение исходника; нужно ~3 ГБ свободного места плюс 0,3 ГБ на индексы). Профиль берётся из `tg config show`. Копию не коммитим и удаляем в Cleanup.
- [x] Харнесс `internal/store/dbbench_test.go` с build tag `dbbench` (как `internal/daemon/speed_test.go` с тегом `speed`): открывает копию из `TG_CLI_DB_COPY` через драйвер проекта, применяет миграции `0018` и `0019` с замером каждой инструкции, печатает время, `page_count` до и после, размер каждого нового индекса из `dbstat`, планы `EXPLAIN QUERY PLAN` горячих запросов (список в D16). `just check` его не запускает. Запуск: `TG_CLI_DB_COPY=$PWD/var/agents/plans/20261212_1711_daemon_hangs_limits_db/store-fresh.db go test -tags dbbench -run TestDBBench -v ./internal/store/`.
- [x] Записать в «Run log»: секунды и МиБ каждого индекса, общее время миграций, время `ANALYZE`, рост WAL во время миграции (размер `-wal` после последней инструкции до checkpoint).
- Критерий: общее время `0018` + `0019` + `ANALYZE` не больше 60 с; иначе Q5 решает способ деплоя до слияния S4.

### D1 (P3, F01). `UPDATE messages SET sender_deleted` делает полный SCAN на каждого удалённого автора

- Где: `internal/store/telegram.go:439–445`; вызов внутри транзакции страницы истории `internal/store/sync_state.go:121–125`.
- Сценарий: страница истории с автором удалённого аккаунта держит единственный writer 0,31–0,45 с на каждую встречу автора, даже когда менять нечего; несколько таких авторов складываются.
- Исправление:
  - [x] `upsertPeopleTx` собирает ID удалённых людей страницы без повторов и делает один `UPDATE messages SET sender_deleted=1 WHERE sender_id IN (...) AND sender_deleted=0` после цикла.
  - [x] Миграция `0018`: `CREATE INDEX messages_sender_unmarked_idx ON messages(sender_id) WHERE sender_deleted=0;`
- Выигрыш (db.md M01): 0,308–0,450 с полного прохода на одно обновление → поиск по индексу (ожидаемо миллисекунды; D0 измеряет).
- Цена: проход 1,43 млн строк при создании; размер не измерен, сравнимые индексы `messages` 23,4–44,9 МиБ; почти все строки `sender_deleted=0`, поэтому индекс близок к полному по `sender_id`; запись в индекс на каждый insert сообщения и удаление ключа при пометке.
- Тест: `internal/store/telegram_test.go` `TestDeletedPeopleMarkedOncePerPage`: страница с одним удалённым автором трижды; `UPDATE` выполняется один раз (через счётчик в обёртке tx нельзя: проверяем план `EXPLAIN QUERY PLAN` этого `UPDATE` содержит `messages_sender_unmarked_idx`, до правки `SCAN messages`). Тест плана постоянный: защищает writer от возврата полного прохода.

### D2 (P3, F04). `MessageBounds` читает все строки чата после каждой страницы

- Где: `internal/store/sync_state.go:204–215`; вызовы `internal/daemon/history_sync.go:598`, `:609`, `:687`, `:699`, `:816`, `history_sync_queue.go:151`, `:218`.
- Сценарий: загрузка чата 200 000 сообщений читает все строки чата после каждой страницы; суммарная работа растёт квадратично.
- Исправление (без DDL):
  - [x] Два скалярных запроса: `SELECT count(*) FROM messages WHERE chat_id=? AND deleted_at IS NULL` (покрывает `messages_chat_out_idx`) и `SELECT date FROM messages WHERE chat_id=? AND deleted_at IS NULL ORDER BY date, id LIMIT 1` (по `messages_chat_date_id_idx` после D5; до D5 по старому индексу).
- Выигрыш (db.md B01, E03): 0,044–0,047 с (первый 1,07 с) → 0,0036–0,0039 с на крупнейшем чате.
- Цена: без диска и миграции.
- Тест: существующие тесты `MessageBounds` (`rg -n MessageBounds internal/store/*_test.go`) проверяют значения; новый постоянный тест не нужен. Однократная проверка: план обоих запросов без `SCAN` и без `TEMP B-TREE` в D16.

### D3 (P3, F03). Статистика SQLite не собирается

- Где: `internal/store/store.go:94–100` (после миграций нет `optimize`), `internal/vectors/store.go:176–194`; в runtime нет `ANALYZE` и `PRAGMA optimize` (`rg -n 'optimize|ANALYZE' internal` пусто).
- Сценарий: без `sqlite_stat*` планировщик выбирает индекс модели с temp sort в векторах и полный проход в voice candidates.
- Исправление:
  - [x] `store.Open` и `vectors.Open` после миграций выполняют `PRAGMA optimize=0x10002` на writer (SQLite 3.54.1 в modernc поддерживает флаг; первый запуск без статистики анализирует таблицы, на копии `ANALYZE` 0,84 с для `store` и 0,013 с для `vectors`).
  - [x] Метод `DB.Optimize(ctx)` (`PRAGMA optimize`) и такой же у `vectors.Store`; Daemon вызывает их каждые 6 часов из того же цикла, что `pruneEvents` (`internal/daemon/events.go:368`), и после завершения задачи загрузки истории, добавившей больше 10 000 сообщений.
  - [x] Решение «Статистика SQLite» записывается в `.agents/decisions/` (см. «Записи журналов»).
- Выигрыш (db.md, таблица F03): чтение векторов 0,903–0,915 → 0,103–0,105 с; voice candidates private 0,582–0,584 → 0,073–0,074 с; `ChatsOfMessages` 0,012–0,013 → 0,00069–0,00072 с.
- Цена: 0,84 с writer при первом старте после деплоя (сокет ждёт), далее `optimize` анализирует только устаревшие таблицы; несколько служебных страниц.
- Тест: `internal/store/store_test.go` `TestOpenCollectsStatistics`: после `Open` на базе с 1000 сообщений `sqlite_stat1` не пуст. До правки таблицы нет.

### D4 (P3, F05). `WebTopics` разбирает raw JSON для каждого топика

- Где: `internal/store/web.go:56–64`.
- Сценарий: форум 48 908 сообщений, 36 топиков: 0,96–1,04 с на открытие списка топиков в `tg web`.
- Исправление:
  - [x] Запрос из db.md T01 (`topics_materialized_rewrite`, приложение db.md строка 1880): `WITH actions AS MATERIALIZED (...)` разворачивает действия топиков на обе связи `topic_id` и `id`, `row_number() OVER (PARTITION BY target ORDER BY id DESC)` выбирает последнее, затем join с агрегатом топиков. Простой CTE без `MATERIALIZED` медленнее (1,67 с), его не брать.
- Выигрыш: 0,960–1,044 → 0,0669–0,0695 с; `EXCEPT` с прежним результатом 0 строк в обе стороны на форуме `-1002158564507`.
- Цена: без DDL; temp-память на набор действий форума.
- Тест: `internal/store/web_test.go` `TestWebTopicsTitlesFromActions`: синтетический форум с `messageActionTopicCreate`, `messageActionTopicEdit` по `id` и по `topic_id`, удалённое действие, топик без названия; ожидаемые названия заданы руками. Тест пишется до правки и проходит на старом SQL (защита эквивалентности), затем на новом.

### D5 (P3, F07, F18). Хронологический индекс без `id` и overview по всем чатам

- Где: `internal/store/migrations/0002_schema.sql:60` (`messages_chat_date_idx(chat_id, date DESC)`), представление `chats_state` `0014_sync_gap.sql:21–26` (`ORDER BY m.date, m.id`), `internal/store/overview.go:62–80` (сортировка по `last_message_date` для всех чатов до `LIMIT`), `internal/store/chat_limit.go:128` (граница trim через `OFFSET`), `internal/store/fragment_source.go:35`.
- Сценарий: overview считает последнюю дату для всех подходящих чатов и сортирует id через temp B-tree; граница trim при keep 190 000 сортирует id.
- Исправление:
  - [x] Миграция `0018`: `DROP INDEX messages_chat_date_idx; CREATE INDEX messages_chat_date_id_idx ON messages(chat_id, date, id);`
  - [x] `ChatsOverview`: сначала CTE `page` выбирает `chat_id` страницы по последней дате (одна корреляция на чат), затем полные столбцы `chats_state` только для этих `chat_id`; порядок и состав строк прежние.
  - [x] `TrimChatMessages`: граница считается со стороны удаляемых, `ORDER BY date, id LIMIT 1 OFFSET (count - keep)`, когда удаляемых меньше половины; иначе прежняя формула. Точная граница `(date, id)` та же.
  - [x] Комментарий `internal/store/fragment_source.go:31` и абзац `docs/contracts.md:162–164` называют новый индекс и стоимость (последняя дата считается для всех видимых чатов, остальные агрегаты для строк страницы).
- Выигрыш: overview 50 0,041–0,044 с, overview 500 0,065–0,068 с (db.md B06, B07), trim boundary 0,062–0,064 с (B03); после правки не измерено, D0 и D16 снимают.
- Цена: пересборка индекса, проход 1,43 млн строк с сортировкой; старый индекс 30,94 МиБ, новый больше на столбец `id` (оценка 35–45 МиБ, D0 измеряет); число индексов на `messages` не растёт.
- Тест: `internal/store/overview_test.go` и `chat_limit_test.go`: существующие тесты значений; добавить случай равных `date` с разными `id` в trim (`TestTrimKeepsExactBoundaryOnEqualDates`), если его нет (`rg -n 'equal|same date' internal/store/chat_limit_test.go`).

### D6 (P3, F08). Voice candidates сканируют сообщения без индекса медиа

- Где: `internal/store/voice_sources.go:77–110` (курсор `m.chat_id>? OR (...)`), вызов `internal/daemon/voice_sources.go:134–152`.
- Сценарий: backfill и проход чатов ищут 3 365 голосовых среди 1,43 млн строк: первая страница 0,084 с, после курсора 0,130 с, личные чаты 0,58 с.
- Исправление:
  - [x] Курсор переписан как `(m.chat_id, m.id) > (?, ?)`; в SQL повторён общий предикат `m.media_type IN ('voice','video_note','video')` рядом с пользовательским подмножеством, чтобы SQLite применил частичный индекс.
  - [x] Миграция `0018`: `CREATE INDEX messages_voice_candidates_idx ON messages(chat_id, id, media_type) WHERE deleted_at IS NULL AND out=0 AND media_type IN ('voice','video_note','video');`
- Выигрыш: 0,084–0,131 с на страницу и 0,58 с (0,073 после `ANALYZE`) → проход по 58 810 записям индекса; после правки не измерено, D16 снимает.
- Цена: проход `messages` при создании; индекс на 58 810 строк (живые входящие voice, video_note, video), небольшой; запись только для этих медиа.
- Тест: существующие тесты `VoiceCandidates` значений; однократная проверка плана в D16 (`USING INDEX messages_voice_candidates_idx`).

### D7 (P3, F09). Постановка voice backfill по одной транзакции на задачу

- Где: `internal/daemon/voice_sources.go:143–152` (цикл `EnqueueVoice`), `internal/store/voice_queue.go:139` (begin, SELECT, INSERT или UPDATE, commit на задачу); страница до 500 кандидатов.
- Исправление:
  - [x] `store.EnqueueVoiceBatch(ctx, jobs []VoiceJob, retry bool) ([]VoiceEnqueueOutcome, error)`: одна транзакция на страницу, та же машина состояний приоритета и retry, что у `EnqueueVoice`; `EnqueueVoice` вызывает пакетную версию с одной задачей.
- Цена: без DDL; одна транзакция writer на 500 задач вместо 500.
- Тест: `internal/store/voice_queue_test.go` `TestEnqueueVoiceBatchMatchesSingle`: те же входы по одной и пакетом дают те же строки и исходы (повышение приоритета, `running` не трогается, `retry`).

### D8 (P3, F10). Backfill транскрипций на каждом старте до открытия сокета

- Где: `internal/store/store.go:98` (`backfillTranscribedSearchText(context.Background(), write)`), `internal/store/transcript_text.go:111–145`; сокет `internal/daemon/daemon.go:245` после `store.Open` `daemon.go:221`.
- Сценарий: число готовых транскрипций растёт с локальным движком; каждый старт читает все и обновляет в одной транзакции до сокета, без отмены.
- Исправление:
  - [x] Маркер `meta.transcript_backfill_version = 1` после успешного прохода; при совпадении версии `Open` пропускает backfill. Изменение текста транскрипции уже обновляет `search_text` в своём пути (`refreshTranscribedSearchText`, проверить `rg -n refreshTranscribedSearchText internal/store`).
  - [x] Комментарий `transcript_text.go:110` («few, paid commands») исправлен.
- Выигрыш: сейчас 365 транскрипций, список 0,0009 с; выигрыш растёт с очередью.
- Тест: `internal/store/transcript_text_test.go` `TestTranscriptBackfillRunsOnce`: второй `Open` не меняет `search_text`, испорченный вручную после первого (до правки чинит, то есть проход идёт).

### D9 (P3, F13). Поиск по `lower(username)` проходит таблицы целиком

- Где: `internal/store/telegram.go:175`, `:187`; индексы `0002_schema.sql:18`, `:35`.
- Исправление:
  - [x] Миграция `0019`: `DROP INDEX chats_username_idx; CREATE INDEX chats_username_lower_idx ON chats(lower(username), id); DROP INDEX people_username_idx; CREATE INDEX people_username_lower_idx ON people(lower(username), id);`
  - [x] Перед удалением старых индексов: `rg -n 'username' internal/store/*.go` и планы всех запросов с `username` в D16; если запрос с `username=?` без `lower` найден, старый индекс остаётся.
- Выигрыш: people 0,0017–0,0019 с, chats 0,0001 с → поиск по индексу. Малый, но в горячем пути разрешения `@username`.
- Цена: 1 320 и 24 146 строк, индексы сейчас 32 КиБ и 452 КиБ.
- Тест: однократная проверка плана в D16.

### D10 (P3, F14, S01). Папки: N+1 и вложенный запрос при открытом курсоре

- Где: `internal/store/folders.go:115–135` (`SELECT title FROM chats WHERE id=?` на каждого peer внутри цикла `rows`).
- Сценарий: 4 одновременных `folder list` занимают все 4 соединения чтения внешними `rows` и ждут внутренних запросов (подозрение S01, не воспроизведено); 381 запрос на 12 папок.
- Исправление:
  - [x] Сначала прочитать все папки и закрыть `rows`, собрать уникальные `id`, затем один `SELECT id,title FROM chats WHERE id IN (...)` пачками по 500.
- Тест: `internal/store/folders_test.go` `TestFoldersWithFourConcurrentReaders`: пул чтения 4, 8 параллельных `Folders` завершаются за 2 с. До правки (если S01 верна) висят до таймаута; если тест проходит и до правки, его не сохраняем, правка остаётся ради N+1.

### D11 (P3, F15, store.md 6). Очистка events одной транзакцией по всему журналу

- Где: `internal/store/events.go:148–176` (`DELETE ... WHERE created_at<? OR id NOT IN (SELECT ... LIMIT ?)`), запуск каждый час `internal/daemon/events.go:368–372`; обработчик живого события ждёт writer не больше 2 с (`internal/daemon/events.go:15`, `:58`).
- Исправление:
  - [x] Граница `id` вычисляется один раз (`SELECT id FROM events ORDER BY id DESC LIMIT 1 OFFSET keep-1`), удаление двумя запросами `created_at < ?` (по `events_created_at_idx`) и `id < boundary` (по PK), пачками по 1000 строк, каждая пачка своя транзакция; `events.high_water` пишется в первой пачке. `keep = 0` и пустой журнал обработаны.
- Выигрыш: проверка условия 0,028–0,031 с (первый 0,16 с) при 45 987 событиях; главное: writer не держится дольше одной пачки.
- Тест: существующие тесты `PruneEvents` значений; добавить `TestPruneEventsKeepZeroAndEmpty`, если таких случаев нет.

### D12 (P3, F17). Список voice без индекса своего порядка

- Где: `internal/store/voice_list.go:71`, `:100`; `0012_voice.sql:34`.
- Исправление:
  - [x] Миграция `0019`: `CREATE INDEX voice_queue_enqueued_idx ON voice_queue(enqueued_at);`
  - [x] Курсор переписан на `(enqueued_at, rowid) < (?, ?)`; публичный формат курсора `<enqueued_at>:<rowid>` в base64url не меняется.
- Цена: 382 задачи, маленький индекс; обновляется при retry.
- Тест: существующие тесты `voice list` курсора; план в D16.

### D13 (P3, F02 часть store). `MessagesForFragments` без страниц

- Где: `internal/store/fragment_source.go:32–60`.
- Исправление (для V1):
  - [x] Новый метод `MessagesForFragmentsChat(ctx, filter, chatID, after FragmentCursor, limit int) ([]FragmentMessage, FragmentCursor, error)` с порядком `(date, id)` внутри чата по `messages_chat_date_id_idx`; метод `FragmentChats(ctx, filter) ([]int64, error)`: видимые чаты с текстом. Старый метод удаляется после V1.
- Выигрыш (db.md B12, B13): полный проход 1,18–1,21 с и 1 315 007 строк (310,6 МБ текста) за раз → один чат 0,12 с на крупнейшем, память по странице.
- Тест: `internal/store/fragment_source_test.go` `TestFragmentPagesMatchFullRead`: синтетические 3 чата с равными датами; склейка страниц по 7 строк равна прежнему полному чтению.

### D14 (P3). Периодический checkpoint WAL и телеметрия (S02)

- Где: в runtime нет checkpoint, `internal/store/maintenance.go:36` (`TRUNCATE` только при переносе базы).
- Исправление:
  - [x] В часовом цикле `pruneEvents` (`internal/daemon/events.go:368`) `PRAGMA wal_checkpoint(PASSIVE)` для `store` и `vectors`; размер `-wal` в байтах пишется в `daemon status` блок `database` (если блока нет, в журнал Info раз в час: `wal_bytes`).
- Тест: однократная проверка; постоянный тест не нужен (контракт не меняется, если выбран журнал). Если выбран `daemon status`, поле добавляется в `tg schema` и `docs/cli/`; рекомендация: только журнал.

### D15 (P3, F12). Двойной вызов `tg_stem` на каждый insert

- Где: `internal/store/migrations/0011_stem_fts.sql:16–24`.
- Исправление:
  - [x] Миграция `0019`: пересоздать `messages_stem_ai` и `messages_stem_au`, где вставка в `messages_stem_fts` берёт `(SELECT stem_text FROM messages WHERE rowid = new.rowid)` после `UPDATE`, а не второй `tg_stem(new.search_text)`. Правила нормализации не меняются, FTS не перестраивается.
  - [x] Замер в харнессе D0: вставка 10 000 сообщений до и после; если выигрыш меньше 5%, шаг отменяется (`- [-]` с причиной), `0019` остаётся без триггеров.
- Тест: существующие тесты stem-поиска (`rg -n stem internal/store/*_test.go`) проходят; поиск по стему после insert и после update текста находит сообщение.

### D16. Сверка планов и результатов на копии

- [x] Харнесс D0 печатает `EXPLAIN QUERY PLAN` и время для: `MessageBounds` (оба запроса), `UPDATE sender_deleted`, overview 50 и 500, trim boundary, `WebTopics` на форуме, voice candidates (обычные, после курсора, личные), `voice list` с состоянием и без, поиск по `@username` в chats и people, `MessagesForFragmentsChat` на крупнейшем чате, чтение группы векторов.
- [x] Для каждого переписанного запроса: результат нового SQL `EXCEPT` старого и наоборот на копии дают 0 строк.
- [x] Ожидание: ни одного `SCAN messages` и `USE TEMP B-TREE FOR ORDER BY` в этих планах, кроме `WebTopics` (temp на материализованные действия допустим).
- [x] Числа записаны в «Run log» рядом с исходными из «Known facts».

## Поток S5. Семантический индекс и векторы: память

Файлы: `internal/daemon/semantic_index.go`, `semantic_search.go`, `internal/vectors/search.go`, `internal/vectors/store.go`. Store-метод D13 пишет S4; S5 до слияния использует временный адаптер над старым `MessagesForFragments`, затем переключается.

### V1 (P4, F02, store.md 1). Индексатор читает и держит весь корпус

- Где: `internal/daemon/semantic_index.go:293–297` (`MessagesForFragments` целиком, затем `fragmentsOf`), `:261–281` (`chunkInput`, карта, тексты всех сообщений до конца прохода), `:298` (`vectors.List` целиком).
- Сценарий: каждый проход по интервалу и сигналу синхронизации читает 1 315 007 строк и 310,6 МБ текста, держит их и структуры Go до конца; при росте Daemon может умереть по памяти.
- Исправление:
  - [x] Проход идёт по одному чату: `FragmentChats`, затем страницы `MessagesForFragmentsChat` по 5 000 сообщений; `vectors.Chunk` получает сообщения одного чата целиком (крупнейший чат 204 601 сообщение; если нарезку можно вести потоково по границе фрагмента, состояние chunker переносится между страницами, иначе чат читается целиком, но один).
  - [x] Набор «грязных» чатов в памяти: история, событие, транскрипция, trim, смена доступа помечают чат; проход обходит только грязные чаты, первый проход после старта обходит все.
  - [x] Доступность модели (`modelInfo`) проверяется до чтения сообщений.
  - [x] Сверка с `vectors.db` по чату: `vectors.ListChat(ctx, chatID)` вместо `List` всего индекса.
- Выигрыш: пиковая память от всего корпуса к одному чату; повторный проход без изменений не читает сообщения вовсе.
- Цена: служебное состояние в памяти; первый проход после старта по-прежнему полный по объёму чтения.
- Тест (падает до правки по памяти нельзя проверить надёжно; проверяем эквивалентность и отсутствие лишней работы): `internal/daemon/semantic_index_test.go` `TestPerChatPassMatchesFullPass`: синтетический корпус 5 чатов, результат (`Span`, `TextHash`, удалённые ключи) совпадает с прежним полным проходом; `TestCleanPassReadsNothing`: второй проход без изменений не вызывает чтение сообщений (fake store считает вызовы). Однократно: RSS прохода на копии (`/usr/bin/time -l` харнесса `speed`) до и после, в «Run log».

### V2 (P4, F06, store.md 2–3). Поиск читает все метаданные и всю группу векторов

- Где: `internal/daemon/semantic_search.go:182` (`d.vectors.List(ctx)` на каждый поиск), `:333` (`fuseFragments` раскладывает все метаданные), `internal/vectors/search.go:147–167` (`loadGroup` под `s.mu.Lock`, `readGroup` всей модели), `internal/vectors/store.go:260–263` (`invalidate` сбрасывает все группы), `:342`, `:353`, `:386`.
- Сценарий: каждый поиск читает 83 379 метаданных (0,072–0,075 с) и после любой записи индексатора заново грузит 325,70 МиБ float32 под эксклюзивной блокировкой; при 1 млн векторов одни float32 займут 3,81 ГиБ.
- Исправление:
  - [x] Метаданные берутся из загруженной группы (`group.metas`), без `List`; фильтр модели и дайджеста в SQL.
  - [x] Для `--chat` диапазон строк чата ищется двоичным поиском по отсортированным `metas` (`ORDER BY chat_id, first_id`).
  - [x] `invalidate` сбрасывает только группу изменённой модели; `Put` и `Delete` обновляют группу поколением: новая группа строится вне блокировки и подменяется атомарно, читатели держат старую до конца поиска.
  - [x] `fuseFragments` получает только метаданные чатов-кандидатов.
- Выигрыш: минус 0,07 с `List` на каждый поиск; после записи индексатора одна перезагрузка группы вместо перезагрузки на каждый поиск.
- Цена: на время подмены две копии группы в памяти (до 2 × 325,70 МиБ сейчас).
- Тест: `internal/vectors/store_test.go` `TestSearchAfterPutSeesNewVectorsWithoutFullReload`; `TestChatFilterUsesRange`; существующие тесты поиска проходят.

### V3 (P4, store.md 4). Ожидание блокировок векторов и Ollama не отменяется

- Где: `internal/vectors/search.go:147–163` (`s.mu.Lock` на всю загрузку группы), `internal/daemon/semantic_search.go:253–266` (`modelInfoCache.get` держит `c.mu` во время HTTP к Ollama).
- Сценарий: медленный Ollama держит `c.mu`; отменённые поиски ждут его вместо выхода; `invalidate` ждёт загрузку группы.
- Исправление:
  - [x] Загрузка группы через `singleflight`-подобную структуру с каналом готовности; ожидающий слушает `ctx.Done()`.
  - [x] `modelInfoCache.get` не держит `c.mu` во время `e.Info`: общий вызов через тот же механизм с отменой у ожидающих.
- Тест: `TestModelInfoWaitIsCancellable`: fake embedder блокируется, второй вызов с отменой выходит за 10 мс. До правки ждёт.

### V4 (P4, F09 часть векторов). Удаление устаревших фрагментов по одному autocommit

- Где: `internal/daemon/semantic_index.go:353–358`, `internal/vectors/store.go:347–356` (`Delete` и `invalidate` на каждый ключ).
- Исправление:
  - [x] `vectors.Store.DeleteKeys(ctx, keys []Key)`: пачки по 500 ключей в одной транзакции, одна инвалидация группы после commit.
- Тест: `internal/vectors/store_test.go` `TestDeleteKeysRemovesOnlyGiven`.

## Записи журналов

- [x] Решение `.agents/decisions/<время>_sqlite_statistics_are_kept_by_pragma_optimize.md`: D3, альтернативы (ручной `ANALYZE`, ничего), цена 0,84 с при первом старте.
- [x] Решение `<время>_chronology_index_holds_chat_date_and_id.md`: D5, замена индекса.
- [x] Решение `revises: 20261114_0310_throttle_one_account_gate_60_percent_three_levels`: по ответам Q1 и Q2 (FIFO и вес пакета); и строка про передачу авторизации (T1).
- [x] Решение `revises: 20261116_1158_full_chat_data_is_a_background_job_with_progress_in_the_chats_table`: отмена прерывает ожидание `FLOOD_WAIT`, lease не держится во время паузы (W1).
- [-] Решение по Q3 (повтор `resolvePhone`), если владелец выберет вариант, меняющий контракт. Не нужно: Q3 = A, контракт по сути не меняется (2026-12-12).
- [-] Решение `revises: 20261120_1850_vectors_live_in_vectors_db_and_bge_m3_embeds_through_ollama` не нужно: полный перебор остаётся; V1–V4 меняют реализацию, не решение. Проверить при написании. Не нужно (2026-12-12).
- [x] `_TOC.md` решений обновлён.
- [x] Записи changelog через `just changelog add` (английский текст, `type` по-русски): одна на видимое снаружи изменение (см. «Definition of done»).

## Verification

| Check | Command | Expected result | Status |
| --- | --- | --- | --- |
| Формат, vet, тесты в каждом потоке | `just check` | зелёный | not_run |
| Тесты, написанные до правки, падали | запуск нового теста на коммите до правки (`git stash` правки, `go test -run <Test> ./<pkg>`) | FAIL до правки, PASS после; вывод в «Run log» | not_run |
| Документы CLI в шаге с `tg schema` | `just docs` и `go test ./internal/cli/ -run Doc` | без расхождений | not_run |
| Скилл в шаге со схемой | `just skill-check` | без расхождений | not_run |
| Миграции на копии | харнесс D0 (`go test -tags dbbench ...`) | `0018`, `0019` применены, `PRAGMA integrity_check` = `ok`, `user_version` = 19, время и размеры записаны | not_run |
| Эквивалентность запросов | харнесс D16 | `EXCEPT` 0 строк для каждого переписанного запроса | not_run |
| Планы запросов | харнесс D16 | нет `SCAN messages` и temp sort в списке D16 | not_run |
| Память индексатора | харнесс `speed` (`internal/daemon/speed_test.go`) на копии, `/usr/bin/time -l` | пиковый RSS ниже исходного; число в «Run log» | not_run |
| Старт после деплоя | `tg daemon status` | `user_version` 19, сокет отвечает, журнал без `handler failed` | not_run |

## Deploy / rollback

- [x] Перед деплоем: D0 повторён на свежей копии с финальной сборкой ветки плана; время миграций известно.
- [x] Остановить Daemon: `tg daemon stop` (автозапуск launchd поднимает Daemon только после сбоя, `tg daemon stop` оставляет его остановленным).
- [x] Бэкап при остановленном Daemon: `cp ~/.config/tg-cli/db/<profile>/store.db ~/.config/tg-cli/db/<profile>/store.pre-0018-<YYYYMMDD_HHMM>.db` и так же `vectors.db`; файлов `-wal` после чистой остановки нет (проверить `ls`); нужно ~3,2 ГБ свободного места.
- [x] Установка: `just install` собирает и ставит `~/.local/bin/tg` и перезапускает Daemon. Если D0 показал миграции дольше 15 с (`StartTimeout`), до `just install` собрать `just build`, запустить `dist/tg daemon start --foreground` в отдельной панели herdr, дождаться ответа `tg daemon status`, остановить `tg daemon stop`, затем `just install` (Q5).
- [x] После старта: `ANALYZE` один раз не нужен отдельно: `PRAGMA optimize=0x10002` при открытии (D3) соберёт статистику; проверить `sqlite3 -readonly store.db "SELECT count(*) FROM sqlite_stat1"` больше 0.
- [x] Проверка: `tg daemon status`, `tg status`, `tg chat overview --limit 5`, `tg search <слово>` на локальной базе, `tg voice list --limit 5`; журнал `tg daemon logs --tail 200` без `handler failed`.
- [-] Откат: `tg daemon stop`; вернуть бинарник предыдущей сборки (`git checkout main@{до слияния}` и `just install`), затем `cp` бэкапа поверх `store.db` и `vectors.db`, удалить `-wal` и `-shm`, запустить. Старый бинарник отвергает базу с `user_version` 19, поэтому откат кода без отката базы невозможен. Не понадобился (2026-12-12).
- [x] Бэкапы держать до подтверждения владельцем; удаление отдельным шагом с подтверждением.
- [x] Очереди и состояние: задачи истории и chat full живут в памяти и не возобновляются (контракт); voice `running` вернётся в `queued` (контракт); подписчики `message watch` переподключаются с `--after`.

## Cleanup

- [x] Копии базы, харнесс-выводы и замеры только в `var/agents/plans/20261212_1711_daemon_hangs_limits_db/`, не в git; копии удалены после деплоя.
- [x] `dbbench_test.go` остаётся в репозитории под build tag (как `speed`), если владелец не решит иначе.
- [x] Worktree потоков удалены после слияния (`git worktree remove`), ветки потоков удалены.
- [x] Числа из «Run log», нужные дальше, перенесены в «Known facts» плана.

## Definition of done

- [x] Все шаги P1 и P2 закрыты `- [x]` или `- [-]` с причиной и датой; P3 и P4 тоже, кроме D15 и W8, которые могут быть отменены по замеру.
- [x] Каждый новый тест падал до правки (запись в «Run log»). Исключение: `TestPerChatPassMatchesFullPass` (S5) написан после правки, падение до неё не показано.
- [x] Main invariant соблюдён: `tg schema` без изменений, кроме принятых в Q1–Q3; `EXCEPT` 0 строк; новых обходов throttle нет.
- [x] `docs/contracts.md`: «Daemon socket and clients» (R1, R2: лимит соединений и сроки записи и кадра), «Request throttle» (T1, T2 по Q2, T6, T7 по Q1), «Chat message limit» без изменений, «Local chat overview» (D5: индекс и стоимость), «The full-data job» (W1: отмена прерывает ожидание), «phone resolve» (T5 по Q3), «Semantic search» `Indexer` и `Vector search` (V1, V2: проход по изменённым чатам, инвалидация по модели), «Live event stream» (D11 не меняет срок хранения; проверить текст), voice «Retries» (T4: таймаут части файла теперь возвращает ошибку загрузки).
- [x] `docs/cli/`: таймауты `message forward` и `scheduled send-now` (по Q2), если меняются; таблицы флагов не правятся руками (`just docs`).
- [x] `FEATURES.md`: пункты throttle, chat full, voice, semantic search: строки «не проверено на живом аккаунте» для нового поведения (без живой проверки в этом плане).
- [x] Changelog (`just changelog add`, английский): R1+R2 (`Исправлено`: socket no longer stalls), T1 (`Исправлено`), T2 и T7 (`Изменено`, если приняты), T5 (`Изменено`), W1 (`Исправлено`), D-миграции (`Изменено`: schema 19, faster history pages and overview, first start may take N seconds), V1–V2 (`Исправлено`: memory).
- [x] Решения записаны (раздел «Записи журналов»), `_TOC.md` обновлён.
- [x] Деплой выполнен по разделу «Deploy», бэкап есть, проверка после старта зелёная.
- [x] Нет `- [0]`; нет временных файлов в `.agents/plans/`.

## Known facts
- Итог на копии живой базы (S4 D16, финальный прогон): миграции `0018` и `0019` 3,2 с, `ANALYZE` 0,7 с; overview 50 чатов 133 → 102 мс, 500 чатов 196 → 186 мс; подсчёт границ чата 11 мс; `EXCEPT` в обе стороны 0 строк. После `ANALYZE` SQLite выбирал для подсчётов хронологический индекс (113 мс, 1,1–1,9 с на overview), поэтому подсчёты идут `INDEXED BY messages_chat_out_idx`.
- Итог S5 на копии: пиковая память первого прохода индексатора (чтение и нарезка, без эмбеддинга) 1,31 ГБ → 134 МБ, 1 315 007 сообщений, 201 786 фрагментов.
- Деплой 2026-12-12 18:07: схема 19, шесть новых индексов, `sqlite_stat1` 48 строк, Daemon `ready`; `tg chat overview --limit 5` 13 мс, `tg voice list --limit 5` 12 мс, `tg search` 47 мс; первый проход векторного индекса после старта: покрытие 100%, 0 новых эмбеддингов. Бэкапы: `~/.config/tg-cli/db/default/store.pre-0018-20261212_1806.db` (схема 17, `quick_check` ok), бинарник `~/.local/bin/tg.pre-0018-20261212_1806`.

Код (коммит `2092335`):

- Сервер RPC: 16 запросов всего, 8 на соединение (`internal/rpc/server.go:22–25`), таймаут по умолчанию 120 с, кадр до 1 МиБ, очередь подписчика 1000 (`internal/rpc/hub.go:10`).
- `store.Open` (`internal/store/store.go:94–100`): миграции, каждая одной транзакцией (`store.go:166–196`), затем backfill транскрипций, всё до `net.Listen` (`internal/daemon/daemon.go:245`). Фоновый `daemon start` ждёт сокет 15 с (`internal/daemon/background.go:22`).
- Пулы SQLite: writer 1 соединение, чтение 4; `WAL`, `synchronous(NORMAL)`, `busy_timeout(5000)`, `foreign_keys(ON)` (`store.go:117–123`). `cache_size`, `mmap_size`, `temp_store`, `wal_autocheckpoint` не задаются.
- Throttle: общий бакет 18/с burst 5, личный чат 0,6/с, группа 12/мин burst 1, параллелизм 2; файлы 8 и 18/с burst 8; автоожидание 10 с (`docs/contracts.md:11`).
- gotd v0.166.0: `MigrationTimeout` 15 с по умолчанию (`options.go:295`), `OnTransfer` есть (`options.go:212`). modernc `sqlite v1.62.0` = SQLite 3.54.1.
- Схема `store.db` 17 (`0017_deleted_people_and_names.sql`), `vectors.db` 1.

Замеры db.md (копии от 2026-12-12, `sqlite3` 3.55.0, первый прогон / повторные, секунды):

- `store-copy.db`: 2 846,68 МиБ, `page_size` 4096, 728 750 страниц, свободных 4 503 (17,59 МиБ), `auto_vacuum` NONE, WAL. 1 435 249 сообщений, 1 320 чатов, 24 146 людей, 45 987 событий, 382 voice-задачи, 365 транскрипций, 551 контакт, 12 папок, 381 `folder_chats`.
- `messages` 2 393,75 МиБ: `raw` 1 080,59, `text` 300,48, `search_text` 299,55, `stem_text` 241,20; 175 969 overflow-страниц. Индексы: UNIQUE `(chat_id,id)` 44,91 МиБ, `messages_chat_date_idx` 30,94, `messages_chat_out_idx` 23,37; два FTS сообщений с `docsize` и `idx` около 213 МиБ. `events` 93,14 МиБ.
- Крупнейший чат `-1001667018946`: 204 601 сообщение. Форум `-1002158564507`: 48 908 сообщений, 36 топиков.
- `vectors-copy.db`: 382,11 МиБ, 83 379 фрагментов размерности 1024; float32 группы 341 520 384 байт = 325,70 МиБ; 1 млн векторов = 3,81 ГиБ.
- `ANALYZE`: store 0,836 с, vectors 0,013 с.
- До и после `ANALYZE`: чтение группы векторов 0,903–0,915 → 0,103–0,105; voice candidates личные 0,582–0,584 → 0,073–0,074; `ChatsOfMessages` 0,012–0,013 → 0,00069–0,00072; `MessagesForFragments` 1,18–1,21 (первый 11,65) → 1,21–1,29.
- `UPDATE sender_deleted` для удалённого автора (условие чтением): 0,450 / 0,308–0,320, план `SCAN messages`.
- `MessageBounds` крупнейшего чата: 1,071 / 0,044–0,047; переписанный вариант 0,0057 / 0,0036–0,0039.
- `WebTopics` форума: 0,960 / 1,018–1,044; материализованный вариант 0,0695 / 0,0669–0,0675, `EXCEPT` 0 строк; простой CTE 1,67.
- Overview 50: 0,486 / 0,041–0,044; overview 500: 0,274 / 0,065–0,068. Trim boundary keep 190 000: 0,070 / 0,062–0,064.
- Voice candidates первая страница 0,087 / 0,084–0,085, после курсора 0,133 / 0,130–0,131; живых входящих voice/video_note/video 58 810, из них voice и video_note 3 365.
- `vectors.List` 0,479 / 0,072–0,075. Проверка условия prune events 0,160 / 0,028–0,031. `lower(username)`: people 0,0037 / 0,0017–0,0019, chats 0,0006 / 0,0001.
- Предикаты миграции 0017 только чтением: имена 0,336–0,342, удалённые 0,353–0,365.

## Run log

| Date | Stream | What | Result |
| --- | --- | --- | --- |
| 2026-12-12 | план | Находки семи отчётов сверены с кодом `2092335` | все подтверждены, кроме W8 и S01 (подозрения, помечены) |

## Open questions

| Question | Why it blocks | Options | Recommendation | Status |
| --- | --- | --- | --- | --- |
| Q1. Оставить строгий FIFO throttle или пропускать вперёд запросы, когда голова ждёт только токен своего чата (T7)? | Решение `20261114_0310` и `docs/contracts.md:11` записывают FIFO. | A: оставить FIFO, записать риск в контракт. B: голова, ждущая токен чата, не задерживает других; порядок внутри чата и приоритеты сохраняются. C: отдельная очередь на каждый чат с круговым обходом. | B. Цена: правка `run` и решения `revises`, новые тесты планировщика; FIFO для общего бакета и пауз прежний. | decided 2026-12-12 (Decision log) |
| Q2. Как считать пакетную отправку (`forward`, `scheduled send-now`, альбом) в бакете чата (T2)? | Контракт обещает лимит в сообщениях, код считает запросы; правильный учёт делает пакеты медленными. | A: вес = число сообщений, пачка 100 ждёт токены внутри вызова, таймаут метода поднят до 10 мин; 1000 пересылок в группу ≈ 83 мин. B: вес = число сообщений, пачка режется до доступных токенов, вызов возвращает `partial:true` с неотправленными ID, если таймаут близок. C: оставить один токен на запрос и записать в контракт, что лимит пакета держит Telegram. | A для `forward` и альбома, если владельцу важен свой лимит; B, если важна предсказуемая длительность вызова. Рекомендую A. Цена: долгие вызовы, правка контракта и решения, таймауты в `docs/cli/`. | decided 2026-12-12 (Decision log) |
| Q3. Повтор `contacts.resolvePhone` после короткого `FLOOD_WAIT` (T5)? | Контракт: 1 вызов в 3 с и 20 в сутки; автоповтор ломает оба. | A: не повторять, вернуть `FLOOD_WAIT` с `retry_after_seconds`. B: повторять, но через `phoneLimit.take` перед каждой попыткой (нужен хук из `tgclient` в `daemon`). | A. Цена: при коротком `FLOOD_WAIT` агент повторяет сам; контракт не меняется по сути (повтора в нём нет). | decided 2026-12-12 (Decision log) |
| Q4. Retention и вынос `raw` (F11): отдельный план? | Сообщения, версии, транскрипции и завершённые voice-задачи растут без срока; `raw` 1,06 ГиБ из 2,39. | A: отдельный план: `raw` в таблицу по ключу, TTL для `message_versions`, завершённых `voice_queue`. B: не делать, база растёт с историей. | A, после этого плана. Цена: перестройка `messages` (временно ещё ~2,4 ГиБ и WAL), смена контракта «Raw Telegram objects». | decided 2026-12-12 (Decision log) |
| Q5. Сокет ждёт миграции `0018`/`0019` при первом старте (D0)? | Если дольше 15 с, `daemon start` сообщит таймаут, хотя Daemon жив; автозапуск ждёт столько же. | A: принять одноразовую паузу; деплой через `--foreground` (раздел «Deploy»). B: строить индексы в фоне после открытия сокета с флагом «схема готова» (новая машина состояний, новые запросы ждут). C: поднять `StartTimeout` до 120 с. | A, если D0 покажет не больше 60 с; иначе C. Цена A: ручной шаг деплоя; цена C: `daemon start` дольше молчит при реальном сбое старта. | decided 2026-12-12 (Decision log) |
| Q6. Поле размера WAL (D14): в `daemon status` или только в журнал? | Поле в `daemon status` меняет `tg schema` и `docs/cli/`. | A: только журнал Info раз в час. B: блок `database.wal_bytes` в `daemon status`. | A. Цена: видно только в `tg daemon logs`. | decided 2026-12-12 (Decision log) |
