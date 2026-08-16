# Response Time Monitoring Service

Репозиторий: <https://github.com/fyod0r1/response-time-monitoring-service>

Сервис принимает события CRM/чата, показывает очередь открытых обращений и SLA, считает метрики и формирует уведомления через transactional outbox. API и worker запускаются отдельно, данные хранятся в PostgreSQL, схема управляется Alembic.

В рамках выбранного контракта одно обращение — это один цикл ожидания первого ответа.
Внешний `ticket_id` сохраняется как `source_ticket_id`, а внутренний UUID используется только
для связей внутри базы. После первого ответа обращение закрывается навсегда; новое сообщение
клиента создаёт новое обращение и должно получить новый `ticket_id` в системе-источнике.

Подробная документация:

- [Архитектура и границы компонентов](docs/architecture.md);
- [Доменная модель, идентификаторы и жизненные циклы](docs/domain-model.md);
- [Транзакции, конкурентность и доставка уведомлений](docs/reliability.md);
- [Индекс документации](docs/README.md).

## Быстрый запуск

```bash
docker compose up --build
```

После healthcheck доступны dashboard на <http://localhost:8000/>, OpenAPI на <http://localhost:8000/docs> и `GET /health`. Остановка с удалением локальных данных:

```bash
docker compose down --volumes
```

### Демонстрационные данные и живая симуляция

Одноразовое начальное наполнение создаёт открытые обращения в состояниях normal, warning и
overdue, три закрытых обращения со временем первого ответа 15, 75 и 220 секунд, а также
проверяет конкурентную доставку 20 одинаковых событий:

```bash
python scripts/demo.py
```

Для продолжительной демонстрации передайте интервал между новыми обращениями. Скрипт сначала
создаст начальный набор, затем будет раз в пять секунд добавлять обращение и закрывать часть
ранее созданных обращений. Остановка — `Ctrl+C`:

```bash
python scripts/demo.py --interval 5
```

По умолчанию ответ в итоге получают 75% новых обращений; задержка выбирается из 15, 45, 90 и
210 секунд, чтобы очередь естественно проходила через разные SLA-состояния. Долю можно изменить
через `--answer-rate 0.9`, а повторный запуск без начального набора выполнить через
`--interval 5 --skip-initial`. Для ограниченного прогона есть `--max-ticks 10`. Все параметры
доступны по `python scripts/demo.py --help`.

## API и гарантии

На границе API используются имена источника: `external_id` идентифицирует событие, а
`ticket_id` — обращение. В read API обращение возвращается с `source_ticket_id`, чтобы его не
путать с внутренним `tickets.id`, который внешнему клиенту не показывается.

| Метод | Назначение |
| --- | --- |
| `POST /api/events` | Атомарно принимает `customer_message` или `employee_response` |
| `GET /api/tickets?direction=...&limit=...` | Открытые обращения от старых к новым; `total` — полное число до `limit` |
| `GET /api/directions` | Отсортированные уникальные направления открытых обращений |
| `GET /api/metrics?from=...&to=...` | Метрики за полуоткрытый UTC-период `[from, to)` |
| `GET /health` | Проверка приложения и реальный запрос к БД |

Для метрик полуинтервал `[from, to)` применяется к разным моментам жизненного цикла:
`created` считается по `tickets.opened_at`, `answered` и медиана — по `tickets.closed_at`,
а `overdue` — по `sla_transitions.transitioned_at`.

Пример клиентского сообщения:

```json
{
  "external_id": "crm-event-1001",
  "event_type": "customer_message",
  "ticket_id": "ticket-501",
  "occurred_at": "2026-08-16T09:00:00Z",
  "customer_id": "customer-42",
  "channel": "crm-chat",
  "direction": "support",
  "text": "Подскажите статус заказа"
}
```

Пример ответа сотрудника:

```json
{
  "external_id": "crm-event-1002",
  "event_type": "employee_response",
  "ticket_id": "ticket-501",
  "occurred_at": "2026-08-16T09:01:15Z",
  "employee_id": "employee-7"
}
```

`occurred_at` обязателен для обоих типов события и всегда задаётся источником. Сервис не
подменяет event time временем приёма: это сохраняет однозначный контракт, воспроизводимый
расчёт SLA и стабильный payload при повторной доставке. OpenAPI описывает клиентское сообщение
и ответ сотрудника как два отдельных варианта, выбранных по `event_type`.

Идентичный повтор `external_id` возвращает `202` с `duplicate: true`. Тот же `external_id` с другим payload или `ticket_id` возвращает `409`, как и ответ с `occurred_at < ticket.opened_at`; транзакция при конфликте откатывается. Первый корректный ответ закрывает ticket, последующие ответы не меняют `first_response_seconds`.

Фрагмент элемента `GET /api/tickets`:

```json
{
  "source_ticket_id": "ticket-501",
  "customer_id": "customer-42",
  "channel": "crm-chat",
  "direction": "support",
  "text": "Подскажите статус заказа",
  "opened_at": "2026-08-16T09:00:00Z",
  "waiting_seconds": 75,
  "sla_status": "warning"
}
```

Основные ответы `POST /api/events`:

| Код | Значение |
| ---: | --- |
| `202` | Событие принято; `outcome` равен `created`, `closed`, `already_closed` или `duplicate` |
| `404` | `employee_response` ссылается на ещё не созданное обращение |
| `409` | Внешний ID уже связан с другим payload/ticket либо ответ предшествует открытию |
| `422` | JSON или обязательные поля не прошли валидацию FastAPI/Pydantic |

Доменные ошибки имеют тело `{"detail": "..."}`. Validation error использует стандартное
тело FastAPI с массивом `detail`, содержащим расположение и причину ошибки.

Идентификаторы, `channel` и `direction` очищаются от внешних пробелов и не могут состоять только из пробелов. Текст сообщения сохраняется без изменения. Timestamp без timezone трактуется как UTC, timestamp с offset нормализуется в UTC.

SLA-пороги строгие согласно формулировке «более 60/180 секунд»: ровно на 60-й секунде ticket ещё normal, ровно на 180-й — warning. Если scan впервые видит уже просроченный ticket, warning и overdue создаются одной транзакцией вместе с двумя outbox-записями. Если поздний ответ закрывает ticket до scan, обработчик ответа атомарно создаёт пропущенные переходы и outbox. Такие уведомления имеют `detected_on_close: true`; обычные scan-уведомления — `false`. `FOR UPDATE SKIP LOCKED` и блокировка ticket не допускают дублей при гонке scan с ответом.

Outbox доставляется at-least-once. Стабильный `outbox_id` служит idempotency key; локальный адаптер подавляет повтор unique constraint. Ошибки получают backoff `1/2/4…`, исчерпанные записи переходят в `dead`, stale claims переоткрываются, а cancellation освобождает текущий batch. API и worker работают отдельными процессами, а адаптер использует кооперативный async I/O: ожидание внешней отправки не занимает event loop API и не удерживает транзакцию HTTP-запроса.

## Dashboard

Frontend — ES-модуль с экспортируемыми функциями рендера. Каждый refresh отменяет предыдущий через `AbortController`; отменённый или устаревший запрос не меняет DOM и не показывает ошибку. Tickets, metrics и directions обновляются одновременно, выбранное направление сохраняется. Внешний текст экранируется, неизвестный SLA получает fallback `Unknown`.

## Локальная разработка и тесты

Python 3.11+ и Node.js:

```bash
python -m venv .venv
.venv/Scripts/pip install -e ".[dev]"
npm install
```

Команды контуров:

```bash
pytest -m "not postgres and not performance" --no-cov  # DB-less unit tests, Docker не нужен
pytest -m "postgres and not performance" --cov-fail-under=0  # isolated PostgreSQL integration
pytest -m "not performance"                  # полный backend с branch gate 92%
pytest -m performance --cov-fail-under=0      # PostgreSQL ingestion/query-plan smoke
python scripts/run_load_test.py --compare-baseline  # isolated HTTP load regression
npm run test:unit                             # Vitest/jsdom с coverage gates
npm run test:e2e                              # Compose + Playwright + Axe, всегда down --volumes
python scripts/run_all_tests.py               # все контуры последовательно
ruff check app tests scripts
mypy app
```

Перед первым E2E-прогоном установите браузеры: `npx playwright install chromium firefox webkit`.

Все DB-тесты используют только PostgreSQL. Integration suite создаёт PostgreSQL 17 через
Testcontainers, применяет Alembic и очищает состояние между тестами. E2E и load suite запускаются
в отдельных Compose projects с новыми volumes и удаляют их в `finally`. Внешний `DATABASE_URL`
для этих контуров не используется, поэтому они не могут записать данные в постоянную dev-базу.

Load regression наполняет отдельную БД 50 000 строками, проверяет готовность по фактическим count,
затем выполняет warm-up и три HTTP-замера по 60 секунд с 20 конкурентными клиентами. Результаты
сохраняются в `test-results/load/`. Сравнение p95 и throughput применяется только при совпадающем
fingerprint Docker-хоста; эталон принимается явной командой
`python scripts/run_load_test.py --accept-baseline`. Это поиск регрессий на стабильном dev/CI-host,
а не оценка production capacity.

### Переменные окружения

| Переменная | По умолчанию | Назначение |
| --- | ---: | --- |
| `DATABASE_URL` | PostgreSQL `app@app` | Async SQLAlchemy URL |
| `WARNING_THRESHOLD_SECONDS` | `60` | Строгая граница warning |
| `OVERDUE_THRESHOLD_SECONDS` | `180` | Строгая граница overdue |
| `SLA_SCAN_INTERVAL_SECONDS` | `2` | Период SLA-scan |
| `OUTBOX_POLL_INTERVAL_SECONDS` | `0.5` | Пауза пустого outbox poll |
| `OUTBOX_RETRY_BASE_SECONDS` | `1` | База экспоненциального backoff |
| `OUTBOX_MAX_ATTEMPTS` | `5` | Число попыток до `dead` |
| `OUTBOX_LOCK_TIMEOUT_SECONDS` | `60` | Время восстановления stale claim |
| `WORKER_BATCH_SIZE` | `100` | Максимальный batch scan/claim |
| `LOG_LEVEL` | `INFO` | Уровень структурированных логов |

Полный копируемый пример находится в `.env.example`. Внутри scope тестового задания
незавершённых обязательных частей нет; известные эксплуатационные ограничения перечислены
ниже, а последовательность production-развития описана в `PRODUCTION.md`.

Последний локальный результат (2026-08-16):

- DB-less backend: 18 passed;
- PostgreSQL 17 integration: 45 passed — API/component, concurrency, atomic recovery, outbox,
  migrations и schema inspection;
- combined backend: 63 passed, 97.56% line/branch coverage при gate 92%;
- performance: 250 успешных inserts и индексный `EXPLAIN`, без hardware-dependent throughput-порога;
- isolated load harness smoke: seed/readiness, HTTP/k6 summary, DB invariants и cleanup подтверждены;
- frontend: 8 passed; 98.43% statements/lines, 100% functions, 86.48% branches;
- E2E: 10 passed в Chromium/Firefox/WebKit, включая business API flows, Axe, mobile overflow, XSS, recovery и настоящий polling;
- Ruff и mypy: passed.

## Ограничения

- Модель хранит один цикл ожидания первого ответа, а не полную переписку. Повторное сообщение
  после закрытия должно прийти с новым `ticket_id`; переоткрытие внешнего тикета не моделируется.
- Доставка at-least-once требует, чтобы внешний messenger принимал `outbox_id` как idempotency key.
- Медиана считается в приложении; для больших периодов разумнее `percentile_cont` или аналитическое хранилище.
- Авторизация и tenant isolation не входят в исходный scope.
- Абсолютные результаты load test с dev-машины не переносятся на production; regression verdict
  возможен только для одинакового fingerprint, а capacity требует prod-like staging.
