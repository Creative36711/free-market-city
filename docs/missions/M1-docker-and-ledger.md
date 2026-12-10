# M1 · Docker-стек и Ledger-ядро

Статус: **Draft (необязательный черновой ориентир для `Reviewer`; при запуске `--plan-next` `Reviewer` сам проектирует первую миссию)** · версия критерия: 1

## Намерение

Локальный технический эксперимент без реальных денег: поднять воспроизводимый
`pnpm` монорепозиторий (`web`, `api`, `worker`, `PostgreSQL 16`, `Redis`) и
доказать на реальной БД целочисленную двойную запись (`Vault`, `Pocket`,
`business_cashbox`, `escrow_*`, `marketing_pool`, `tax_obligations`,
`fiscal_policies`, `referral_accruals`), БД-триггеры целостности,
`idempotency_key + request_hash`, целочисленные комиссии и рефералку `FMC-D-023`,
а также базовый `dev-auth` (Bearer token) вместе с обкаткой процесса на `B0`/`A0`.

## Контекст и зависимости

- Фаза: `P1` — exit-гейты зафиксированы блоком `phase` в
  `M1-docker-and-ledger.json` (`gates_version: 1`, см. `FMC-D-027`).
- Принятые правила и blueprint-ы:
  - `docs/architecture/TECH-STACK.md` (`FMC-D-005`)
  - `docs/architecture/LEDGER-BLUEPRINT.md` (`FMC-D-016`, `FMC-D-017`, `FMC-D-019`, `FMC-D-020`, `FMC-D-023`)
  - `docs/architecture/AUTH-AND-TMA.md` (`FMC-D-008`, `FMC-D-016`, `FMC-D-019`, `FMC-D-020`)
  - `docs/process/DECISIONS.md` (`FMC-D-001`…`FMC-D-023`)
- Нужен независимый reviewer: да (`Economy & Security Auditor` + `Integration & Migration Auditor`,
  семейство `google` для изоляции от `deepseek`/`anthropic`/`openai`).

## Инварианты

- Суммы только в целых `BIGINT` (`bigint`), `cached_balance >= 0` (`CHECK` в БД для всех игровых/коммерческих счетов).
- Запрет прямого `UPDATE balance` и append-only защита (`BEFORE UPDATE OR DELETE` триггер на `ledger_entries` и `ledger_postings`), плюс **БД-триггер `AFTER INSERT ON ledger_postings`**, атомарно обновляющий `ledger_accounts.cached_balance` (прямой внешний `UPDATE cached_balance` запрещён триггером).
- Таблица `regions(id, slug, name, parent_id, tier, center_x, center_y, created_at)` закладывается с M1 (с seed `downtown-01`), чтобы `district_treasury` и `tax_obligations` сразу ссылались на валидный `region_id`.
- Двойная запись (`SUM(delta) == 0`) проверяется в PostgreSQL `DEFERRABLE` constraint-триггером на каждой проводке и функцией сверки `reconcile_ledger()`.
- Повтор с тем же `idempotency_key` и тем же `request_hash` возвращает прежний результат без повторного списания; повтор с **другим** `request_hash` → ошибка **`409 idempotency_key_conflict`**.
- `packages/domain` не импортирует HTTP/UI/DB/Redis SDK.
- `dev-auth` блокируется при старте, если `NODE_ENV=production` или `ALLOW_DEV_AUTH !== "true"`.

## Критерии приёмки

| Метка | Наблюдаемый результат | Команда/действие | Negative case |
|---|---|---|---|
| c1 | Чистый локальный Docker-контур поднимает PostgreSQL 16 + Redis и прогоняет миграции с нуля (включая `regions(parent_id, tier)`) | `docker compose up -d --wait && pnpm --filter @fmc/db migrate` | Повторный прогон миграций идемпотентен без ошибок и потери данных |
| c2 | Целочисленный расчёт комиссий (`FMC-D-023`: бытовой налог `1–5%`, стакан `1–3%+2%`, вывод `5%`, `2%` net-deposit, `15%` `micro-Bucks` referral, дивиденд сверх `reserve_floor`) и закон сохранения суммы работают в `packages/domain` | `pnpm --filter @fmc/domain test` | Отрицательные/нулевые суммы, переполнение и вывод Казны ниже `reserve_floor` отклоняются |
| c3 | Двойная запись в PostgreSQL (`append-only`, `SUM(delta)=0`, БД-триггер `cached_balance`, `request_hash`, `reconcile_ledger()`) выдерживает гонку на последние средства и повтор после таймаута | `pnpm --filter @fmc/db test` (concurrent `Promise.all`, replay, `reconcile_ledger()`) | Нехватка баланса (`< 0`), прямой `UPDATE cached_balance`, попытка `UPDATE/DELETE` истории, несбалансированная проводка и конфликт `idempotency_key` с другим payload (`409`) отклоняются с полным rollback |
| c4 | `apps/api` и `apps/web` поднимают сквозной `dev-auth` (Bearer access/refresh token) + healthcheck с показом `Vault`/`Pocket` | `pnpm --filter @fmc/api test && pnpm --filter @fmc/web build` | В `NODE_ENV=production` запрос `dev-auth` отклонён (`403`/`disabled`) |
| c5 | Оракул `B0` и шаблонный `apps/worker` проходят статику, healthcheck и `typecheck` | `python3 tools/orchestrator/orchestrator.py --check && pnpm typecheck` | Негативные инварианты в `--self-test` и невалидный контракт/тип завершаются с `rc != 0` |

## Не входит

- Изометрическая 2.5D-карта `PixiJS`, спрайты зданий и ходьба (это `M2`).
- Биржевой стакан, еда/порча, LLM-провайдер/`Groq` (`M3`–`M7`).
- Реальный `Telegram initData` и `TON Connect` (`M6`, `M10`).

## Scope и режим исполнения

Разрешённые пути исполнителей:
`package.json`, `pnpm-workspace.yaml`, `tsconfig.base.json`, `compose.yaml`,
`.env.example`, `packages/domain/**`, `packages/db/**`, `packages/contracts/**`,
`apps/api/**`, `apps/web/**`, `apps/worker/**`, `docs/evidence/**`.

Запрещённые пути/изменения:
Секреты в `.env`, реальные ключи LLM-провайдера (`NANO_GPT_API_KEY`)/TON/Telegram,
платные внешние вызовы.
Исполнители не редактируют `docs/missions/*.json` (статусы карточек обновляет
только `Reviewer` / оркестратор). На локальном ПК одновременно
запускается не более `2` исполнителей поверх одного общего Docker-стека.

## Cost / Risk gate

```text
cost: local-full
risk: economy
reason: Миссия создаёт ядро ledger, таблицы пользователей/балансов и auth-границы.
minimum commands: docker compose up -d --wait && pnpm --filter @fmc/db migrate && pnpm test && pnpm typecheck && pnpm build
external approval (if needed): не требуется (всё локально, без реальных денег)
```

## Карточки

См. машиночитаемый манифест `docs/missions/M1-docker-and-ledger.json` (запуск на данном этапе: ручной/полуавтоматический через `git worktree` + API после сухой репетиции на тестовом репо с `:free`):
- `K0` (`bootstrap_workspace_engineer`) — базовый каркас монорепозитория (`compose.yaml` с именем `fmc-local` только для общих `postgres`+`redis`, `pnpm`, `packages/contracts`, `apps/worker`);
- `A0` (`integration_migration_auditor`, `google`) — независимая проверка оракула `K0`; **`K1a` и `K3` зависят от `A0`** (не стартуют до прохождения `A0`);
- `K1a` (`ledger_economy_engineer`) — `packages/domain` (целочисленные комиссии `ceil` min-1, коридор ИИ-Мэра, `reserve_floor`, Вариант Б рефералка `2% + 15%` с `micro-Bucks`, инвариантные unit-тесты);
- `K1b` (`ledger_economy_engineer`) — `packages/db` (`regions`, `users`, `12` типов счетов включая `venture_seed`, триггеры БД, `fiscal_policies`, `referral_accruals`, `referral_bonus_queue`, `tax_obligations`, инвариант резервного потолка в `reconcile_ledger()`, конкурентные тесты);
- `K2` (`backend_auth_engineer`) — `apps/api` (`Bearer/refresh` + `dev-auth` + endpoint балансов);
- `K3` (`pixijs_world_ui_engineer`) — `apps/web` минимальная оболочка входа и отображения `Vault`/`Pocket`;
- `A1` (`economy_security_auditor`, `google`) — кросс-семейный аудит экономики/безопасности `K1a`, `K1b` и `K2`;
- `A2` (`integration_migration_auditor`, `google`) — финальный сквозной аудит после `A0, K1a, K1b, K2, K3, A1` и чистый прогон `G2` по `all` (`c1..c5`).

## Финальный оракул

В чистом состоянии на merge SHA:
1. `python3 tools/orchestrator/orchestrator.py --check` (`rc=0`)
2. `docker compose up -d --wait && pnpm --filter @fmc/db migrate` (`rc=0`)
3. `pnpm test && pnpm typecheck && pnpm build` (`rc=0`)
4. `git diff --check origin/main...HEAD` (`rc=0`)

## Rollback

Остановить локальный стек `docker compose down -v` и откатить PR-коммит миссии
`M1` в `main` (миграции до Фазы 1 в проде отсутствуют).
