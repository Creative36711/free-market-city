# FreeMarket City · схема счетов Ledger и обязательств (до M1)

Статус: **утверждённый blueprint Фазы 0 (`FMC-D-016`, уточнено `FMC-D-017`, `FMC-D-019`, `FMC-D-020`, `FMC-D-023`)**.
Фиксирует точную структуру двойной записи, БД-триггеры целостности,
правила `idempotency_key`, фискальный коридор ИИ-Мэра, реферальный аккумулятор
`micro-Bucks`, лимиты субсидий/`marketing_pool` и антифрод-поля до первой
миграции в Миссии M1.

---

## 1. Инварианты ядра и защита на уровне PostgreSQL (`FMC-D-020`)

- Все суммы хранятся исключительно в **целых `BIGINT` Bucks** (`100 Bucks = 1 USDT`).
- **Запрет отрицательного баланса на уровне БД (`CHECK`):** для всех
  игровых и коммерческих счетов (`account_type != 'external_custody_liability'`)
  вешается табличный констрейнт `CHECK (cached_balance >= 0)`.
- **Append-only журнал на уровне БД (триггер):** таблицы `ledger_entries` и
  `ledger_postings` защищены триггером `BEFORE UPDATE OR DELETE`,
  выбрасывающим ошибку (`ledger is append-only`) — историю нельзя изменить
  даже ошибкой в коде приложения.
- **Проверка двойной записи (`DEFERRABLE` constraint trigger):** в конце каждой
  SQL-транзакции PostgreSQL проверяет, что для каждого затронутого `entry_id`
  выполняется `SUM(delta) == 0`, а каждое движение привязано к бизнес-операции
  (`operation_type`, `reference_type`, `reference_id`).
- **Жёсткая идемпотентность с проверкой тела (`idempotency_key` + `request_hash`):**
  - формат ключа с пространством имён: `<subsystem>:<operation>:<id>` (ключи
    разных подсистем не пересекаются);
  - `ledger_entries` хранит `UNIQUE (idempotency_key)` и `request_hash TEXT NOT NULL`
    (SHA-256 канонического payload команды);
  - повтор с **совпадающим** `request_hash` возвращает сохранённый результат
    без новой проводки; повтор с **другим** `request_hash` отклоняется
    ошибкой **`409 idempotency_key_conflict`**.
- **Прямой `UPDATE balance` запрещён + БД-триггер `cached_balance` + сверка (`reconcile_ledger()`):**
  `ledger_accounts.cached_balance` обновляется **исключительно БД-триггером**
  `AFTER INSERT ON ledger_postings` внутри той же транзакции (блокировка
  `SELECT ... FOR UPDATE` по `account_id` в детерминированном порядке; прямой
  `UPDATE ledger_accounts SET cached_balance = ...` из прикладного кода
  блокируется через session GUC `SET LOCAL fmc.ledger_internal = 'on'` и
  триггер `BEFORE UPDATE OF cached_balance ON ledger_accounts`); для проверки
  целостности предусмотрена функция `reconcile_ledger()`, проверяющая сразу 2
  инварианта: (1) `cached_balance == SUM(ledger_postings.delta)` по всем
  счетам и (2) потолок резервного обеспечения `SUM(all accounts except external_custody_liability) == -external_custody_liability.cached_balance` (и отдельно по игровым/городским счетам `<= external_custody_liability`).
- **Иерархия регионов (`regions`):** с M1 заводится таблица `regions(id, slug,
  name, parent_id REFERENCES regions(id), tier, center_x, center_y, created_at)`
  с seed-записью первого квартала (`downtown-01`), чтобы `district_treasury` и
  `tax_obligations.region_id` сразу ссылались на валидный `region_id` без
  миграционного долга перед M8–M9.
- **Граница внешнего резерва:** внутренняя двойная запись гарантирует
  согласованность внутренней книги; в Фазе 5 поверх неё добавляется отдельная
  независимая сверка с внешним on-chain резервом (`TVL`).

---

## 2. Типы счетов (`ledger_accounts.account_type`)

Чтобы в M4/M8/M9 не переделывать схему БД, с M1 закладываются все типы счетов:

| Тип счёта | Владелец (`owner_type`) | Назначение и правила |
|---|---|---|
| `user_vault` | `user` | Личный защищённый депозит. Ввод/вывод и переводы в `user_pocket`. **Недосягаем для налётов и штрафов.** |
| `user_pocket` | `user` | Оборотный и рисковый капитал игрока на руках (зарплата, покупки, залог, цель мелких карманных рисков/штрафов). |
| `business_cashbox` | `business` | **Отдельный счёт предприятия** (не личный `user_pocket` владельца!). Выручка, выплата зарплат, `Property Tax` и цель ограблений бизнеса (в т.ч. когда владелец в КПЗ). |
| `escrow_order` | `order` | Временная блокировка Bucks под активный лимитный ордер на покупку в биржевом стакане. |
| `escrow_auction` | `auction` | Временная блокировка ставки на 12-часовом аукционе выкупа (перебитая ставка мгновенно возвращается в `user_pocket`). |
| `district_treasury` | `region` | Публичная казна квартала/района (**`100%` бытового налога `1–5%` без утечки в рефералку**, `1–3%` стакана, `70%` престижа, `95%` аукционов выкупа, `100%` налога на имущество, штрафы/залоги). Защищена неприкосновенной 14-дневной подушкой `reserve_floor`. |
| `platform_revenue` | `system` | Чистый доход платформы (`2%` стакана, `30%` престижа, `5%` аукциона выкупа, **`5%` комиссия при выводе средств**, плюс `15–30%` дивиденд профицита Казны сверх `reserve_floor`). С прямых рыночных поступлений (без `surplus_dividend`): `15%` при наличии реферера идёт в `referral_payable`, а `25%` автоматически дозаправляют `marketing_pool` до целевого уровня. |
| `referral_payable` | `user` | Начисленная партнёру доля (**Вариант Б · `FMC-D-025`, строго `1` уровень `depth=1`**): `2%` с чистого прироста депозитов из `marketing_pool` (`7`-дневный вестинг + clawback при раннем выводе) **+ `15%` пожизненно от всех сборов Платформы** (`2%` стакана, `5%` вывода, `30%` престижа, `5%` выкупа), выплачиваемых приглашённым игроком (без отчислений из городской Казны). |
| `marketing_pool` | `system` | Оборотный буфер для **`2%` депозитных выплат** партнёрам (`CHECK (cached_balance >= 0)`). Стартово пополняется владельцем (`$50–$100` из `external_custody_liability`) и далее автопополняется на `25%` от прямых сборов `platform_revenue` (без `surplus_dividend`) до динамической цели `GREATEST(20 000 Bucks, 2% от чистых депозитов за 30 дней)`. При нехватке средств срабатывает `degraded_referral` (остаток в `referral_bonus_queue`). |
| `subsidy_reserve` | `system` | Недельный резерв дотаций владельца (**строго до `3 400 Bucks/нед`**, пн–вс `UTC`, без месячного буфера — `FMC-D-021`); **пополняется явной проводкой владельца из подтверждённого входящего резерва (`external_custody_liability`)**, никогда не «рисуется» из воздуха. |
| `venture_seed` | `system` | Возвратный стартовый оборотный капитал для ИИ-управляемых предприятий (`Diner`, `Plant` и др. до их выкупа на аукционе — `E-1`). Пополняется владельцем из `external_custody_liability` (в Фазах 1–4 `test-Bucks`, в Фазе 5 — возвратный буфер), позволяя ИИ-бизнесам честно платить первые зарплаты и возвращая исходный seed обратно при выкупе бизнеса игроками. |
| `external_custody_liability` | `system` | Контр-счёт внешнего резерва (`TON/BEP-20/TRC-20` в Фазе 5+ и `test-faucet` в Волнах 0–2). |

---

## 2a. Фискальная политика ИИ-Мэра, дивиденд Казны и реферальный учёт (`FMC-D-023`)

1. **Таблица `fiscal_policies` (жёсткий коридор в PostgreSQL через `CHECK`):**
   - `region_id UUID PRIMARY KEY REFERENCES regions(id)`
   - `domestic_tax_bps INT NOT NULL DEFAULT 300 CHECK (domestic_tax_bps BETWEEN 100 AND 500)` (`1%–5%` на бытовые сделки)
   - `orderbook_treasury_bps INT NOT NULL DEFAULT 300 CHECK (orderbook_treasury_bps BETWEEN 100 AND 300)` (`1%–3%` в Казну + фикс `200 bps` = `2%` Платформе)
   - `property_tax_mult_bps INT NOT NULL DEFAULT 10000 CHECK (property_tax_mult_bps BETWEEN 5000 AND 15000)` (`0.5×–1.5×`)
   - `surplus_dividend_bps INT NOT NULL DEFAULT 2000 CHECK (surplus_dividend_bps BETWEEN 1500 AND 3000)` (`15%–30%` с излишка Казны сверх 14-дневной подушки, базово `20%` — `E-6`)
   - `last_adjusted_at TIMESTAMPTZ` (кулдаун не чаще 1 раза в 24 часа)
2. **Неприкосновенная подушка Казны и дивиденд профицита:**
   - `reserve_floor = GREATEST(5000, 14 * avg_daily_city_spend)` (минимум `$50` + 14-дневный операционный буфер города);
   - при расчёте дивиденда `surplus = GREATEST(0, treasury_balance - reserve_floor)`; проводка `district_treasury → platform_revenue` никогда не опускает остаток `district_treasury` ниже `reserve_floor`.
3. **Округление налогов, вестинг `2%` бонуса (`degraded_referral`) и точность `15%` (`referral_accruals`, `FMC-D-024/025`):**
   - **Правило округления всех ненулевых ставок (`bps > 0`):** строго **`ceil` с минимумом `1 Buck`**: `fee = max(1, (S * bps + 9999) // 10000)` (`S = 20 @ 3% → 1 Buck`, `S = 80 @ 3% → 3 Bucks`, `S = 100 @ 3% → 3 Bucks`);
   - **`users.high_water_mark_deposits BIGINT NOT NULL DEFAULT 0` + `CHECK (referred_by IS NULL OR referred_by <> id)`:** `1` уровень рефералки (запрет самоприглашения и многоуровневых цепочек); при депозите `D` база `2%` бонуса равна `GREATEST(0, total_net_deposits_after - high_water_mark_deposits)`. Для защиты от самореферала и арбитража бонус `2%` проходит **`7`-дневный вестинг** (`referral_vesting_queue` → `referral_payable`) при наличии минимальной игровой активности (≥ `3` смен или `1` сделки) и подлежит `clawback` в `marketing_pool` при выводе депозита раньше `7` дней; при нехватке `marketing_pool` (`degraded_referral`) остаток ставится FIFO в `referral_bonus_queue`;
   - **виртуальный счётчик `referral_accruals(referrer_id, referred_user_id, source_scope, micro_balance BIGINT NOT NULL DEFAULT 0)`** (`1 Buck = 100 micro-Bucks`): начисляет `15%` **строго от сборов Платформы** (`platform_revenue` от стакана, вывода, престижа и выкупа; **не** из бытовых налогов города). Не запирает деньги (100% целых `Bucks` лежат в `platform_revenue`, пока `micro_balance >= 100` не переведёт `LEAST(F_plat, micro_balance / 100)` из текущей комиссии Платформы в `referral_payable`); при закрытии реферального аккаунта остаток `< 100 micro-Bucks` обнуляется.

---

## 3. Недоимки и налоги без отрицательного баланса (`tax_obligations`)

Поскольку `balance < 0` запрещён (`FMC-D-008`), неуплаченный налог на бизнес
(7 дней → возврат на аукцион) или квартиру (`14` дней → освобождение и перенос
вещей в `District Office`) **не уводит счёт в минус**, а оформляется через
таблицу выставленных обязательств **`tax_obligations`**:

- `id UUID PRIMARY KEY`
- `region_id UUID NOT NULL`
- `entity_type TEXT NOT NULL` (`'business' | 'apartment' | 'house'`)
- `entity_id UUID NOT NULL`
- `account_id UUID NOT NULL` (счёт списания: `business_cashbox` или `user_pocket`)
- `amount_due BIGINT NOT NULL`
- `period_key TEXT NOT NULL` (идемпотентный ключ расчётного периода, напр. `2026-W49` или `2026-12-03`)
- `status TEXT NOT NULL` (`'unpaid' | 'paid' | 'delinquent' | 'foreclosed'`)
- `first_missed_at TIMESTAMPTZ NULL`
- `delinquency_days INT NOT NULL DEFAULT 0`

**Механика списания:**
1. Воркер в начале периода пытается атомарно списать `amount_due` с
   `account_id` в `district_treasury`.
2. Если средств достаточно → создаётся проводка, `status = 'paid'`.
3. Если средств не хватает → счёт **остаётся `>= 0`**, запись получает
   `status = 'unpaid'` / `'delinquent'`, игроку уходит уведомление, а по
   достижении `7` дней (бизнес) или `14` дней (жильё) срабатывает протокол
   возврата/выселения с переносом личных вещей на склад `District Office`.

---

## 4. Игровой баланс vs предметы (отказ от «ваучеров»)

- Никакого третьего денежного баланса вроде `promo_voucher` в ledger нет.
- Анти-софтлок подработка в `District Office` выдаёт **натуральный непередаваемый
  предмет `Municipal Ration`** (восстанавливает Сытость/Энергию, не продаётся
  на стакане и не конвертируется в Bucks).
- Инвариант #1 (`VISION.md`: *«Нет эмиссии Bucks без подтверждённого входящего
  резерва»*) остаётся абсолютно чистым.

---

## 5. Задел в таблице `users` под Фазу 5 и стратегия перехода с `test-Bucks`

### Поля антифрода и депозитного потолка на `users` (добавляются в M1 как default)

Без гео/KYC-ограничений (`FMC-D-019`), только базовые игровые защитные поля:
- `withdrawal_frozen BOOLEAN NOT NULL DEFAULT FALSE` (оперативный флаг `Trust & Safety` против взломов/ботоферм);
- `risk_score SMALLINT NOT NULL DEFAULT 0` (базовый антифрод-индекс);
- `referred_by UUID NULL REFERENCES users(id) CHECK (referred_by IS NULL OR referred_by <> id)` и `high_water_mark_deposits BIGINT NOT NULL DEFAULT 0` (защита `2%` депозитного бонуса и запрет самоприглашения);
- `device_fingerprint_hash TEXT NULL` (ограничение дотационных смен на устройство/личность против мультиаккаунтов).

### Переход `test-Bucks` (Волны 0–2) → Real `USDT` (Фаза 5)

1. **`test-Bucks` никогда не конвертируются в реальные `USDT` 1:1.**
2. Перед включением Фазы 5 выполняется жёсткий **Genesis Economic Reset**:
   - тестовый мир и баланс `test-Bucks` обнуляются (архивируется финальный
     снимок бета-сезона);
   - сохраняются учётные записи (`users`, `auth_identities`), реферальные связи
     ранних партнёров и памятные нематериальные бейджи бета-тестеров;
   - призовые награды Волны 2 (`$50–$100 USDT`) выплачиваются напрямую или
     зачисляются на чистый прод-баланс из подтверждённого стартового резерва.
