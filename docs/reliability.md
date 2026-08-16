# Транзакции и надёжность

## Атомарность входящего события

Inbox insert и доменное изменение выполняются в одном `session.begin()`:

```text
insert inbound event
        +
create/close ticket
        +
optional SLA transitions and outbox
        |
      commit
```

Ошибка на любом шаге откатывает всё. Поэтому событие не может считаться обработанным без тикета,
а повторная доставка после сбоя может безопасно выполнить операцию заново.

## Конкурентная идемпотентность

Предварительный `SELECT` подвержен TOCTOU: два запроса одновременно могут не увидеть строку.
Вместо этого сервис использует unique constraint и атомарный `INSERT ... ON CONFLICT DO NOTHING
RETURNING`. Один запрос становится владельцем обработки, остальные после разрешения конфликта
проверяют сохранённый canonical payload.

Ответ сотрудника и SLA scan блокируют изменяемый тикет через `FOR UPDATE`. Scan использует
`SKIP LOCKED`, поэтому несколько worker делят batch и не ждут строки, уже взятые другим worker.
Unique constraints на transition и outbox остаются последней защитой от повторного alert.

## Transactional outbox

Переход SLA и намерение отправить уведомление создаются одной транзакцией. Это устраняет dual
write между доменным состоянием и внешним side effect.

```text
pending --claim--> processing --success--> sent
   ^                    |
   |                    +--temporary error/backoff--+
   |
   +----------- stale claim / cancellation ---------+

processing --attempts exhausted--> dead
```

Claim — короткая транзакция, которая выбирает доступные записи через `FOR UPDATE SKIP LOCKED`,
помечает их `processing`, устанавливает `locked_at` и увеличивает `attempts`. Внешний `await`
выполняется после commit, поэтому сеть не удерживает row lock или транзакцию.

## Гарантия доставки и crash windows

Доставка имеет семантику at-least-once:

| Момент падения | Что произойдёт |
| --- | --- |
| До commit claim | Запись остаётся `pending` |
| После claim, до отправки | Stale `processing` вернётся в `pending` по timeout |
| После отправки, до `sent` | Возможен повторный внешний вызов |
| После `sent` | Работа завершена |

Для подавления последнего повтора получатель должен использовать стабильный `outbox_id` как
idempotency key. Локальный адаптер демонстрирует это уникальной записью `NotificationDelivery`.

## Метрики и временные границы

`GET /api/metrics` использует полуоткрытый период `[from, to)`: начало включено, конец исключён.
Так соседние окна не считают событие на общей границе дважды. `created` относится к `opened_at`,
`answered` и медиана — к `closed_at`, `overdue` — к `SLATransition.transitioned_at`.
