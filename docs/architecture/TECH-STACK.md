# FreeMarket City · технический стек и архитектура (Фаза 0)

Статус: **утверждённое направление Фазы 0 (`FMC-D-005`)**. Код приложения и
Docker-файлы ещё не создаются — они стартуют в Фазе 1 (Миссия 1).

## 1. Выбранный стек и структура репозитория

Единый **pnpm monorepo** (TypeScript везде) + **PostgreSQL 16** + **Redis** в
Docker Compose:

```text
apps/
  web/         React + Vite + TypeScript + PixiJS v8 + Tailwind CSS (+ TMA SDK)
  api/         Fastify + TypeScript (REST/JSON, WebSocket/SSE, Telegram initData, auth)
  worker/      Отдельный фоновый процесс (тики ИИ-агентов, планировщик, крипто-поллинг)
packages/
  domain/      Чистое доменное ядро (правила экономики, формулы комиссий, типы команд)
  db/          Миграции PostgreSQL, SQL-запросы/репозитории, ledger-транзакции
  i18n/        Словари UI (en/ru → es/pt-BR), глоссарий и build-time проверка
  contracts/   Общие DTO, Zod-схемы API/WS и валидация команд ИИ
```

### Почему `React (Vite) + Fastify`, а не `Next.js`

1. **Игровой real-time и WebSocket/SSE:** FreeMarket City держит живую карту
   (координаты игроков, облачка чата, тики стакана и событий). В `Fastify`
   долгоживущие WebSocket/SSE-соединения, rate limits и связка с Redis работают
   напрямую без ограничений serverless/Next-роутинга.
2. **PixiJS 2.5D + Telegram Mini App:** клиенту не нужен SSR — это интерактивное
   canvas-приложение (SPA/PWA) внутри браузера и Telegram WebView. Vite даёт
   быстрый bundle, мгновенный HMR и минимальный оверхед на локальном ПК (`FX-8320E`,
   `SATA HDD`).
3. **Разделение прав для ИИ-разработки:** `packages/domain` и `packages/db`
   полностью изолированы от UI и HTTP — их легко покрывать быстрыми unit- и
   concurrency-тестами и отдавать профильному `Ledger & Economy Engineer` с узким
   `Scope`.
4. **Плавный деплой на прод:** `apps/web` — на Vercel / Cloudflare Pages / Nginx;
   `apps/api` + `apps/worker` — в одном или двух контейнерах на VPS/Render;
   `db` и `redis` — локально в Docker, на проде managed или на том же VPS.

## 2. Поток данных и границы доверия

```text
[Web / Telegram Mini App]
   │  HTTPS + WebSocket/SSE (команды с idempotency_key)
   ▼
[apps/api · Fastify] ──► валидация auth/initData + Zod + rate limit (Redis)
   │
   ├──► [packages/domain + packages/db] ──► PostgreSQL 16 (ACID, SELECT ... FOR UPDATE)
   │                                         └─ неизменяемый ledger + JSONB статы
   └──► [Redis] ──► presence/координаты, кэш переводов (hash:lang), cooldowns

[apps/worker] (раз в 10–15 мин)
   ├──► читает компактный JSON-снимок рынка
   ├──► вызывает LLM-провайдера (решение ИИ) и пишет полный лог решения
   └──► отправляет ТЕ ЖЕ валидируемые команды в доменный сервис (без обхода БД!)
```

### Жёсткие архитектурные границы

- **Единственный источник денежной истины — PostgreSQL 16** (таблица счетов +
  двойная запись проводок). Redis может полностью очиститься при перезапуске —
  ни один Buck и ни один предмет при этом не теряется.
- **ИИ-воркер не ходит в таблицы балансов напрямую:** он проходит те же
  доменные проверки, лимиты и комиссии 5%, что и живой игрок.
- **Логика и расчёты без привязки к фреймворку:** `packages/domain` не
  импортирует Fastify, React, PixiJS, Redis или SDK провайдера LLM — только чистый
  TypeScript и целочисленную арифметику (`bigint`).
- **Массовый локальный детерминизм:** при сбое внешнего API (LLM-провайдер/Groq)
  воркер переходит на детерминированный fallback-режим (базовое удержание смен
  и рыночных цен), а чат доставляется в оригинале без блокировки игры.
- **Аварийный рубильник и бэкапы (`FMC-D-012`):** в Redis/БД предусмотрен
  флаг экстренной паузы (`MAINTENANCE_READ_ONLY`), замораживающий денежные
  переводы, стакан и выводы без остановки просмотра балансов; автоматические
  бэкапы PostgreSQL выносятся на отдельный том/хранилище.

## 3. Выбор библиотек для ключевых узлов (ориентир до M1)

- **Валидация контрактов:** `zod` (единые схемы для фронта, API, WS и ответов ИИ).
- **PostgreSQL-клиент / миграции:** `postgres` (`postgres.js`) или `pg` + строгие
  SQL-миграции (прозрачные транзакции `SELECT ... FOR UPDATE` без скрытой магии ORM).
- **2.5D-карта:** `pixi.js` v8 (изометрическая сортировка по Z/Y, спрайтовые атласы
  из Blender, сглаженный zoom/pan под мышь и touch).
- **Тестирование:** `vitest` (unit + integration + конкурентные тесты PostgreSQL)
  и `playwright` (smoke desktop + mobile viewport под TMA).
- **Пакетный менеджер:** `pnpm` (экономия места на SATA HDD и быстрая установка).