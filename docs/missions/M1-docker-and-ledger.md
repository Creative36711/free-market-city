# M1 · Docker-стек и Ledger-ядро

Статус: **Draft (ожидает подтверждения владельца на закрытие Фазы 0)** · версия критерия: 1

## Намерение

Поднять воспроизводимый локальный `pnpm` монорепозиторий (`web`, `api`, `worker`,
`PostgreSQL 16`, `Redis`) и проверить на реальной БД целочисленную двойную запись
(`Vault`, `Pocket`, `business_cashbox`, `escrow_*`, `tax_obligations`),
`idempotency_key`, инвариант комиссии `2%/3%` и базовый `dev-auth` (Bearer token)
в связке с обкаткой процесса на `B0`.

## Контекст и зависимости

- Принятые правила и blueprint-ы:
  - `docs/architecture/TECH-STACK.md` (`FMC-D-005`)
  - `docs/architecture/LEDGER-BLUEPRINT.md` (`FMC-D-016`)
  - `docs/architecture/AUTH-AND-TMA.md` (`FMC-D-008`, `FMC-D-016`)
  - `docs/process/DECISIONS.md` (`FMC-D-001`…`FMC-D-016`)
- Нужен независимый reviewer: да (`Economy & Security Auditor` + `Integration & Migration Auditor`).

## Инварианты

- Суммы только в целых `BIGINT` (`bigint`), `balance >= 0` для всех игровых/коммерческих счетов.
- Запрет прямого `UPDATE balance` в обход `ledger_entries` + `ledger_postings`.
- Повторная доставка команды с тем же `idempotency_key` возвращает прежний результат без повторного списания.
- `packages/domain` не импортирует HTTP/UI/DB/Redis SDK.
- `dev-auth` блокируется при старте, если `NODE_ENV=production` или `ALLOW_DEV_AUTH !== "true"`.

## Критерии приёмки

| Метка | Наблюдаемый результат | Команда/действие | Negative case |
|---|---|---|---|
| c1 | Чистый локальный Docker-контур поднимает PostgreSQL 16 + Redis и прогоняет миграции с нуля | `docker compose up -d --wait && pnpm --filter @fmc/db migrate` | Повторный прогон миграций идемпотентен без ошибок и потери данных |
| c2 | Целочисленный расчёт комиссии `5%` (`2%/3%/referral`) и закон сохранения суммы работают в `packages/domain` | `pnpm --filter @fmc/domain test` | Отрицательные/нулевые суммы и переполнение отклоняются |
| c3 | Двойная запись в PostgreSQL (`Vault`, `Pocket`, `business_cashbox`, `escrow_*`, `tax_obligations`) выдерживает гонку и повторный `idempotency_key` | `pnpm --filter @fmc/db test` (concurrent `Promise.all` + replay) | Недостаток баланса не уводит счёт `< 0` и не меняет баланс при rollback |
| c4 | `apps/api` и `apps/web` поднимают сквозной `dev-auth` (Bearer access/refresh token) + healthcheck с показом `Vault`/`Pocket` | `pnpm --filter @fmc/api test && pnpm --filter @fmc/web build` | В `NODE_ENV=production` запрос `dev-auth` отклонён (`403`/`disabled`) |
| c5 | Оракул `B0` и шаблонный `apps/worker` проходят статику и healthcheck, соблюдая лимит ≤2 агентов на одном Docker-контуре | `python3 tools/orchestrator/orchestrator.py --check && pnpm typecheck` | — |

## Не входит

- Изометрическая 2.5D-карта `PixiJS`, спрайты зданий и ходьба (это `M2`).
- Биржевой стакан, еда/порча, `OpenRouter`/`Groq` (`M3`–`M7`).
- Реальный `Telegram initData` и `TON Connect` (`M6`, `M10`).

## Scope

Разрешённые пути:
`package.json`, `pnpm-workspace.yaml`, `tsconfig.base.json`, `compose.yaml`,
`.env.example`, `packages/domain/**`, `packages/db/**`, `packages/contracts/**`,
`apps/api/**`, `apps/web/**`, `apps/worker/**`, `docs/evidence/**`.

Запрещённые пути/изменения:
Секреты в `.env`, реальные ключи OpenRouter/TON/Telegram, платные внешние вызовы.

## Cost / Risk gate

```text
cost: local-full
risk: economy
reason: Миссия создаёт ядро ledger, таблицы пользователей/балансов и auth-границы.
minimum commands: docker compose up -d --wait && pnpm --filter @fmc/db migrate && pnpm test && pnpm typecheck && pnpm build
external approval (if needed): не требуется (всё локально, без реальных денег)
```

## Карточки

См. машиночитаемый манифест `docs/missions/M1-docker-and-ledger.json`:
- `B0` — репетиция оракула и базовый каркас монорепозитория (`compose.yaml`, `pnpm`, `packages/contracts`);
- `K1` — `packages/domain` + `packages/db` (`ledger_accounts`, `tax_obligations`, `users`/`auth_identities`, конкурентные тесты);
- `K2` — `apps/api` + `apps/worker`-заглушка (`Bearer/refresh` + `dev-auth` + endpoint балансов);
- `K3` — `apps/web` минимальная оболочка входа и отображения `Vault`/`Pocket` (после `B0`);
- `A1` — кросс-семейный аудит и чистый прогон `G2` по `all` (`c1..c5`).

## Финальный оракул

В чистом состоянии на merge SHA:
1. `python3 tools/orchestrator/orchestrator.py --check` (`rc=0`)
2. `docker compose up -d --wait && pnpm --filter @fmc/db migrate` (`rc=0`)
3. `pnpm test && pnpm typecheck && pnpm build` (`rc=0`)
4. `git diff --check` (`rc=0`)

## Rollback

Остановить локальный стек `docker compose down -v` и откатить PR-коммит миссии
`M1` в `main` (миграции до Фазы 1 в проде отсутствуют).
