# FreeMarket City

Кроссплатформенный многопользовательский экономический симулятор в сеттинге
современных США: Web/Telegram Mini App, изометрический город на PixiJS, рынок
игроков, валюта Bucks с привязкой `100 Bucks = 1 USDT` и автономные ИИ-агенты.

**Текущий статус: Фаза 0 завершена (`FMC-D-026`). Проводится переход к Миссии M1
после апгрейда локального ПК до 16 ГБ ОЗУ и пополнения баланса NanoGPT (`FMC-D-028`).**

**Лицензия (`LICENSE`):** `All Rights Reserved` — код, спецификации и ассеты
являются проприетарной собственностью Владельца и **не** разрешены к копированию
или использованию третьими лицами несмотря на временную публичность репозитория.

## Документы

- [Базовые правила мира (Phase 0 Baseline)](docs/product/GAME-RULES-BASELINE.md)
- [Схема счетов Ledger и обязательств (до M1)](docs/architecture/LEDGER-BLUEPRINT.md)
- [Античит, модерация и правила Fair Play](docs/product/FAIR-PLAY-AND-MODERATION.md)
- [План плейтестов, `:free` ИИ-тестов и Soft Launch](docs/product/PLAYTEST-AND-LAUNCH.md)
- [Продуктовый черновик и концепция](docs/product/VISION.md)
- [Масштабирование мира: от Квартала до Планеты](docs/product/SCALING-WORLD.md)
- [Дорожная карта фаз (черновик)](docs/product/PHASES.md)
- [Бэклог отложенных находок `S2`/`S3`](docs/product/BACKLOG.md)
- [Технический стек и границы архитектуры](docs/architecture/TECH-STACK.md)
- [Единый аккаунт Web + TMA и локальный HTTPS](docs/architecture/AUTH-AND-TMA.md)
- [2.5D Style Brief (Blender + PixiJS + Nano Banana)](docs/art/STYLE-BRIEF-25D.md)
- [Сетка карты 32×32 и модель проходимости (до M2)](docs/art/MAP-GRID-AND-PASSABILITY.md)
- [2.5D Арт-референсы стартового квартала (9 файлов)](docs/art/references/README.md)
- [Local-first процесс разработки](docs/process/LOCAL-WORKFLOW.md)
- [Итоговый документ выхода из Фазы 0 (`Phase 0 Exit`)](docs/process/PHASE-0-EXIT.md)
- [Памятка подготовки локального ПК владельца](docs/process/LOCAL-PC-SETUP.md)
- [Шаблон миссии и задачи](docs/process/MISSION-TEMPLATE.md)
- [Шаблон выхода из фазы (`PHASE-N-EXIT.md`)](docs/process/PHASE-EXIT-TEMPLATE.md)
- [Проект контракта Миссии M1 (Draft)](docs/missions/M1-docker-and-ledger.md)
- [Чек-лист независимой проверки](docs/process/REVIEW-CHECKLIST.md)
- [Скиллы агентов: формат и защита от гниения](docs/process/SKILLS.md)
- [Каталог скиллов](skills/README.md)
- [Визуальные референсы как гейт](docs/process/VISUAL-REFERENCES.md)
- [Шаблон стилевой карточки](docs/process/STYLE-CARD-TEMPLATE.md)
- [Гигиена репозитория (храповик)](docs/process/HYGIENE.md)
- [Внешние сервисы как источники сырья](docs/process/EXTERNAL-SERVICES.md)
- [Реестр ассетов](docs/art/ASSET-REGISTRY.md)
- [Граница «ядро процесса / профиль проекта»](docs/process/PROCESS-CORE.md)
- [Журнал решений (`FMC-D-001`…`FMC-D-029`)](docs/process/DECISIONS.md)
- [Вход для coding-агентов](AGENTS.md)
- [Детерминированный локальный оркестратор и тиры моделей](tools/orchestrator/models.json)
- [Профили ролей и зоны записи](tools/orchestrator/roles.json)
- [Скрипт оркестратора (CLI и HTML-доска)](tools/orchestrator/orchestrator.py)
- [Боевой раннер оркестратора (`--plan-next`)](tools/orchestrator/run.py)
- [Утилита вырезки хромакея из `narthex`](tools/art/cutout-chromakey.py)
- [Шаблон сцены Blender 5.3 (орто-камера 2:1 и `.pivot.json`)](tools/art/blender_iso_template.py)

## Направление

Local-first вместо Arena/ScriptCat/Supabase-моста: Git и GitHub — источник кода,
фаз, миссий, решений и evidence; Docker Compose — воспроизводимое окружение;
детерминированный Python-оркестратор (`$0`) и подчинённые `Executors`/`Auditors`
под единоличным руководством `Reviewer` (`run.py --plan-next`);
CI и кросс-семейная проверка (`Auditor` + 3-семейный `Arbiter` при споре) — приёмка.