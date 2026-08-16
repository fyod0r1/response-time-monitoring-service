# Проверка проекта

## Автоматический полный прогон

```bash
python scripts/run_all_tests.py
```

Скрипт запускает DB-less и PostgreSQL/Testcontainers backend-тесты, performance smoke, Vitest и Playwright. Integration, E2E и load-контуры создают отдельные PostgreSQL instances/volumes и не используют dev-базу. E2E выполняет `docker compose down --volumes --remove-orphans` в `finally`, включая неуспешный прогон.

Ключевые требования можно воспроизвести отдельно:

```bash
pytest tests/postgres/test_postgres.py -m postgres --cov-fail-under=0 -k "twenty_identical or late_response or slow_adapter"
pytest tests/test_sla_outbox.py --cov-fail-under=0 -k "repeated_sla or transition_and_outbox"
pytest tests/test_metrics.py --cov-fail-under=0
```

Нагрузочный regression-контур запускается отдельно:

```bash
python scripts/run_load_test.py --compare-baseline
```

Он создаёт уникальный Compose project, применяет migrations, наполняет БД до проверенных 50 000
events/tickets, запускает k6 и всегда удаляет volume. Абсолютные цифры dev-host не описывают
production capacity; baseline сравнивается только на совпадающем fingerprint.

PostgreSQL-сценарий `late_response_rolls_back_on_failure_and_recovers_on_redelivery` проверяет rollback и повторную доставку. `late_response_and_sla_scan_are_serialized_without_missing_thresholds` проверяет гонку закрытия со scan, а быстрый API-тест подтверждает `detected_on_close: true` в обеих outbox-записях.

## Ручная демонстрация

```bash
docker compose up --build --detach --wait
python scripts/demo.py
```

Скрипт проверяет 20 конкурентных повторов одного события, создаёт открытые normal, warning и
overdue обращения, а также три закрытых обращения с первым ответом через 15, 75 и 220 секунд.
На чистой БД после завершения видны `created: 7`, `answered: 3`, медиана 75 секунд и четыре
открытых обращения. Значение `overdue` обновляет worker и поэтому может появиться с небольшой
задержкой.

Откройте <http://localhost:8000/> и проверьте метрики, SLA-статусы, фильтр направлений и polling.
Чтобы dashboard продолжал меняться во время презентации, запустите long-running режим:

```bash
python scripts/demo.py --interval 5
```

Раз в пять секунд создаётся новое обращение. По умолчанию 75% новых обращений планируются к
ответу с задержкой 15, 45, 90 или 210 секунд, остальные остаются открытыми. Скрипт работает до
`Ctrl+C`. Полезные варианты:

```bash
python scripts/demo.py --interval 2 --answer-rate 0.9
python scripts/demo.py --interval 5 --skip-initial
python scripts/demo.py --interval 5 --random-seed 42
python scripts/demo.py --interval 1 --skip-initial --max-ticks 10
```

В OpenAPI удобно показать следующие контракты:

1. Создать `customer_message` и повторить тот же JSON — второй ответ `duplicate`.
2. Повторить `external_id` с другим `direction` — `409`, исходный ticket не изменён.
3. Отправить `employee_response` раньше `opened_at` — `409` и rollback inbound event.
4. Запросить `/api/tickets?limit=1` — одна запись в `items`, но полный `total`.
5. Запросить `/api/directions` — уникальный отсортированный список открытых направлений.
6. Проверить `/api/metrics?from=...&to=...` на границах полуинтервала `[from, to)`.

Очистка:

```bash
docker compose down --volumes
```

## Последнее подтверждение

На 2026-08-16 локально прошли 18 DB-less и 45 PostgreSQL integration-тестов, вместе 63 теста с 97.56% coverage; также прошли performance smoke, 8 Vitest и 10 Playwright тестов. Короткий isolated load smoke подтвердил seed/readiness, k6 summary, DB invariants и cleanup.
