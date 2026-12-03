# FreeMarket City

Кроссплатформенный многопользовательский экономический симулятор в сеттинге
современных США: Web/Telegram Mini App, изометрический город на PixiJS, рынок
игроков, валюта Bucks с привязкой `100 Bucks = 1 USDT` и автономные ИИ-агенты.

**Текущий статус: Фаза 0 — подготовка процесса, архитектуры и правил мира.
Код приложения, Docker-каркас и игровые механики ещё не создаются.**

## Документы

- [Базовые правила мира (Phase 0 Baseline)](docs/product/GAME-RULES-BASELINE.md)
- [Схема счетов Ledger и обязательств (до M1)](docs/architecture/LEDGER-BLUEPRINT.md)
- [Античит, модерация и правила Fair Play](docs/product/FAIR-PLAY-AND-MODERATION.md)
- [План плейтестов, `:free` ИИ-тестов и Soft Launch](docs/product/PLAYTEST-AND-LAUNCH.md)
- [Продуктовый черновик и концепция](docs/product/VISION.md)
- [Масштабирование мира: от Квартала до Планеты](docs/product/SCALING-WORLD.md)
- [Дорожная карта фаз (черновик)](docs/product/PHASES.md)
- [Технический стек и границы архитектуры](docs/architecture/TECH-STACK.md)
- [Единый аккаунт Web + TMA и локальный HTTPS](docs/architecture/AUTH-AND-TMA.md)
- [2.5D Style Brief (Blender + PixiJS + Nano Banana)](docs/art/STYLE-BRIEF-25D.md)
- [Сетка карты 32×32 и модель проходимости (до M2)](docs/art/MAP-GRID-AND-PASSABILITY.md)
- [2.5D Арт-референсы стартового квартала (9 файлов)](docs/art/references/README.md)
- [Local-first процесс разработки](docs/process/LOCAL-WORKFLOW.md)
- [Памятка подготовки локального ПК владельца](docs/process/LOCAL-PC-SETUP.md)
- [Шаблон миссии и задачи](docs/process/MISSION-TEMPLATE.md)
- [Проект контракта Миссии M1 (Draft)](docs/missions/M1-docker-and-ledger.md)
- [Чек-лист независимой проверки](docs/process/REVIEW-CHECKLIST.md)
- [Российский контур: этапы, гео-гейт и пути развития (`FMC-D-019`, `FMC-D-020`)](docs/legal/RU-GUARDRAILS.md)
- [Журнал решений (`FMC-D-001`…`FMC-D-020`)](docs/process/DECISIONS.md)
- [Вход для coding-агентов](AGENTS.md)
- [Детерминированный локальный оркестратор и тиры моделей](tools/orchestrator/models.json)
- [Профили ролей и зоны записи](tools/orchestrator/roles.json)
- [Скрипт оркестратора (CLI и HTML-доска)](tools/orchestrator/orchestrator.py)
- [Утилита вырезки хромакея из `narthex`](tools/art/cutout-chromakey.py)
- [Шаблон сцены Blender 5.3 (орто-камера 2:1)](tools/art/blender_iso_template.py)

## Направление

Local-first вместо Arena/ScriptCat/Supabase-моста: Git и GitHub — источник кода,
фаз, миссий, решений и evidence; Docker Compose — воспроизводимое окружение;
Python-оркестратор и редкий `Planner` вместо постоянного LLM-Координатора;
CI и независимая проверка другим семейством моделей — приёмка (`Acceptance Lead`).