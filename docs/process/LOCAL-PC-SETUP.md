# Памятка подготовки локального ПК владельца (Windows 10 + 16 GB RAM + HDD)

Статус: **инструкция для развёртывания локальной фабрики разработки**.
Оптимизирована под конфигурацию: Windows 10 Pro 64-bit, AMD FX-8320E,
16 GB DDR3, NVIDIA GTX 1050 Ti 4 GB, 465 GB SATA HDD.

---

## 1. Ограничение памяти WSL2 / Docker Desktop (`.wslconfig` и `settings.json`)

Без явного лимита Docker Desktop со временем забирает 8–10+ ГБ RAM и
вызывает жёсткий своп на SATA HDD (а на временном ПК с `8 ГБ` ОЗУ может вообще
не запуститься с ошибкой `Not enough memory to start Docker Desktop`).

- При **8 ГБ RAM** (временная конфигурация): в Docker Desktop `Settings → Resources → Memory`
  и в `.wslconfig` задайте **`2 GB` (`memoryMiB: 2048`, `cpus: 4`, `swapMiB: 1024`)** —
  этого достаточно для PostgreSQL 16 + Redis + тестов без перегрузки Windows.
- При **16 ГБ RAM**: в `.wslconfig` / `Docker\settings.json` можно поднять до **`4–6 GB`**:

Создайте или обновите файл `C:\Users\<ВАШ_ПОЛЬЗОВАТЕЛЬ>\.wslconfig`:

```ini
[wsl2]
memory=2GB   # на 8 ГБ ОЗУ (на 16 ГБ ОЗУ можно поднять до 6GB)
processors=4
swap=1GB
localhostForwarding=true
```

После сохранения выполните в PowerShell: `wsl --shutdown` и перезапустите Docker Desktop.
Остаток ~10 ГБ останется системе Windows 10, браузеру, IDE и Blender.

---

## 2. Необходимый минимум программ до старта Миссии 1

1. **Git for Windows** (актуальная версия с включённым `git worktree`).
2. **Docker Desktop** (WSL2 backend, выделено место под образы Postgres 16 + Redis).
3. **Python 3.11+** (для локального детерминированного оркестратора `tools/orchestrator/orchestrator.py` — сторонние библиотеки не требуются, только стандартная библиотека).
4. **Node.js 22 LTS + `pnpm`** (через `corepack enable`).
5. **Blender 5.3** (для будущих 2.5D-рендеров в M2/M7: включить CUDA для GTX 1050 Ti и CPU OpenImageDenoise).
6. **Бесплатные 2D/3D-утилиты (`$0`):** Python `Pillow` (для `tools/art/cutout-chromakey.py`), `Mixamo` (бесплатные анимации для Blender), `Free Texture Packer` + `oxipng`/`cwebp` (сборка и сжатие спрайт-атласов под Telegram WebView).
7. **`cloudflared`** (понадобится ближе к M6 для HTTPS-туннеля в Telegram Mini App).

---

## 3. Режим бережного отношения к SATA HDD

- Держите проект в быстром доступном каталоге (например `C:\dev\free-market-city`),
  а папку с рендерами/исходниками `.blend` — вне Git (путь игнорируется или
  хранится отдельно).
- Не запускайте `docker compose down -v` в обычных задачах: удаление и
  пересоздание томов Postgres/Redis и `node_modules` на SATA HDD отнимает минуты.
  Чистая переустановка `G2` делается только в конце миссии.
- При параллельной работе **`1–2` API-агентов** используйте `git worktree`
  (например, `..\fmc-wt-k1`), шаря **один** локальный Docker Compose стек и
  локальный store `pnpm` (`pnpm config set store-dir C:\dev\.pnpm-store`). Не
  поднимайте отдельные БД/Redis на каждый worktree, чтобы не загнать WSL2 в своп.

---

## 4. API-ключи и предохранители (когда будете готовы к запуску агентов)

Создайте локальный `.env.local` (строго вне Git — уже в `.gitignore`):

```dotenv
# Разработка (оркестратор и агенты) — провайдер задан в models.json -> provider
NANO_GPT_API_KEY=...
DEV_DAILY_CAP_USD=3.00

# Однократный override провайдера без правки models.json (FMC-D-028)
# LLM_PROVIDER=openrouter
# LLM_BASE_URL=https://openrouter.ai/api/v1
# LLM_API_KEY=sk-or-...

# Игровой ранним-тест (понадобится позже, в M5/M7)
GROQ_API_KEY=gsk_...
GAME_AI_DAILY_CAP_USD=1.00
```

- Провайдер выбирается блоком `provider` в `tools/orchestrator/models.json`
  (`name` / `base_url` / `api_key_env` / `batch_supported`). Переезд обратно на
  OpenRouter — правка этого блока, кода не требует (`FMC-D-028`).
- **На стороне кабинета провайдера** (сейчас NanoGPT) обязательно поставьте
  **дневной лимит на ключе** (`$` и/или число запросов): локальный ledger —
  телеметрия, а серверный лимит — реальный стоп-клапан.
- **Оплата (NanoGPT):** только крипта (минимум `$0.10`, без комиссии, `+3%`
  бонус, без KYC), **не карта**. Храните на балансе ровно рабочий минимум
  (`$10` на смоук + M1), а не «на будущее».
- **HTTP 402 = конец денег:** оркестратор останавливается в
  `BLOCKED_WAIT_OWNER`, пополнение и решение — за Владельцем.
- Перед первым запуском агентов обязательно выполните:
  ```powershell
  python tools/orchestrator/orchestrator.py --check
  ```
