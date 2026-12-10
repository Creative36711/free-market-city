# FreeMarket City · Phase 0 Exit Summary

Статус: **Фаза 0 завершена (`FMC-D-001`…`FMC-D-026`, 2026-12-03).**
Переход к **Фазе 1 (Миссия `M1` как платный замер на `$5` с `--no-batch`)** возможен сразу после закрытия 2 физических действий Владельца.

---

## 1. Что зафиксировано и проверено в Фазе 0

- **Архитектура и инварианты денег (`TECH-STACK.md`, `LEDGER-BLUEPRINT.md`):**
  - `pnpm` TS-монорепо (`@fmc/domain`, `@fmc/db`, `@fmc/contracts`, `@fmc/api`, `@fmc/web`, `@fmc/worker`);
  - PostgreSQL 16 (`BIGINT` Bucks, append-only журнал, `DEFERRABLE SUM(delta)=0`, триггер `cached_balance`, `idempotency_key + request_hash -> 409`, `regions(parent_id, tier)`, `tax_obligations`, `fiscal_policies`, `12` типов счетов включая `marketing_pool` и `venture_seed`, резервный инвариант в `reconcile_ledger()`).
- **Экономика и правила мира (`GAME-RULES-BASELINE.md`, `PLAYTEST-AND-LAUNCH.md`, `SCALING-WORLD.md`):**
  - нулевая утечка бытовых налогов (`1%–5%`, база `3%`, `ceil` min `1 Buck`) — **100% остаётся в городе**;
  - коридор ИИ-Мэра (раз в 24ч) с 14-дневной подушкой `reserve_floor` и дивидендом `15%–30%` (база `20%`) сверх подушки;
  - рефералка Вариант Б (`2%` от чистого прироста депозитов с 7-дневным вестингом/clawback из `marketing_pool` + `15%` пожизненно от доходов Платформы);
  - разделение неограниченной F2P-прогрессии и квотированных денежных госзаказов (`≤ 3 400 B$/нед` + `venture_seed`), модель окупаемости (`250–350 WAU`) с учётом газа.
- **Арт-стандарт (`STYLE-BRIEF-25D.md`, `MAP-GRID-AND-PASSABILITY.md`, `docs/art/references/`):**
  - 9 визуальных референсов, строгий `2:1` орто-шаблон Blender 5.3 (`tools/art/blender_iso_template.py`), хромакей (`tools/art/cutout-chromakey.py`), калибровочный рендер до M2.
- **Локальный оркестратор и CI (`tools/orchestrator/*`, `.github/workflows/ci.yml`):**
  - иерархия `Reviewer (Opus sync+cache) → Executors (worktree) → Cross-family Auditors (:batch/vision) → 3rd-family Arbiter`;
  - белый список команд оракула без `shell=True` + очистка секретов (`D-1`), `--verify-models` (`D-2`), post-oracle scope check (`D-6`), фильтр `node_modules`/бинарников (`D-7`), телеметрия по моделям/карточкам (`D-9`), единый Docker-стек `fmc-local` (`D-12`), `--open-pr` (`D-13`);
  - `test_engine.py` (`12/12`), `orchestrator.py --check`, `pytest`, арт-тесты, защита `main`.

## 2. Что осознанно отложено на следующие миссии

- Детальные контракты `M2–M11` — планируются автономно `Reviewer` по одной миссии через `run.py --plan-next` (`FMC-D-022`).
- Полная Threat Model `AUTH-AND-TMA` — перед `M6` (`TON Connect` / публичный TMA).
- Внешний прод-хостинг, домен и реальная кастодия `USDT` — перед Фазой 5 (после Волны 2).
- Расширение протокола исполнителя с полных файлов на search/replace-патчи (`D-5`) — при росте файлов в `M2+`.

## 3. Чек-лист перед запуском `M1` (действия Владельца)

1. **ОЗУ 16 ГБ на целевом ПК** (временно стоит 8 ГБ; `M1` запускается после апгрейда до 16 ГБ).
2. **Пополнить баланс OpenRouter** (после пополнения прогнать `python3 tools/orchestrator/run.py --verify-models`, затем `python3 tools/orchestrator/run.py --plan-next --mode production --budget-usd 5 --no-batch` с таймбоксом 3 часа как замер 5 метрик: время/карточка, $/принятая карточка, попыток/карточка, вмешательства Владельца, точка стопа).
3. **Внекодовые заметки Владельца (не блокируют `M1`):**
   - `LICENSE` оформлен как `All Rights Reserved` (код/доки/ассеты брать нельзя несмотря на временную публичность; перевод репо в `private` — позже по усмотрению Владельца);
   - при работе с реальными сетями/Telegram Mini App позже держать отдельный личный чек-лист требований платформ вне репозитория (`FMC-D-019`);
   - при завершении работ с временным ПК отключить `Supabase` (`relay-bridge`), когда мост больше не нужен.

---

**Дополнение от 2026-12-10 (`FMC-D-028`, не переписывает историю закрытия).**
Пункт 2 ниже («пополнить баланс OpenRouter») исполняется на **NanoGPT**: провайдер
переключён блоком `models.json → provider`, баланс `$10`, перед M1 — живой смоук
`$0.3–0.5` и `--verify-models`. Если бан OpenRouter будет снят, возврат — правка
того же блока без изменения кода.
