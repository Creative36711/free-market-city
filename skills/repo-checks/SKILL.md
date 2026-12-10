---
name: repo-checks
version: 1
verified_at: 2026-12-10
owner: Reviewer
applies_to: "любая правка процесса, кода оркестратора или документов перед коммитом/PR"
verify: "python3 tools/hygiene/hygiene.py --self-test"
---

# repo-checks · что прогнать перед PR

## Когда применять

Перед каждым коммитом, который меняет код `tools/**`, процессные документы,
манифесты миссий или CI. Это дешёвый прогон ($0, без сети) против дорогого
красного CI.

## Процедура

```bash
# 1. Инварианты конфигов, ролей и манифестов миссий
python3 tools/orchestrator/orchestrator.py --check

# 2. Синтаксис всех python-инструментов
python3 -m py_compile tools/orchestrator/*.py tools/hygiene/*.py

# 3. Детерминированные тесты движка (без сети и без денег)
python3 tools/orchestrator/test_engine.py

# 4. Гигиена: мусор не вырос выше базовой линии (FMC-D-029)
python3 tools/hygiene/hygiene.py --check

# 5. Внутренние markdown-ссылки и пробелы
python3 tools/art/cutout-chromakey.py --self-test
python3 tools/art/blender_iso_template.py --self-test
git diff --check
```

## Ожидаемый результат

- `orchestrator check: PASS`
- `test_engine: PASS (…/…)`
- `hygiene: PASS (… known findings, 0 regressions)`
- `git diff --check` — без вывода

## Грабли этой среды

- `pytest` локально **не установлен** (PEP 668): не использовать
  `--break-system-packages`, гонять `test_engine.py` напрямую. В CI `pytest`
  ставится и запускается отдельным шагом.
- `markdown-links` проверяется в CI отдельным скриптом; локальный аналог —
  тот же regex-прогон, что в `.github/workflows/ci.yml`.
- Если гигиена показывает регрессию — **не** править baseline ради зелени:
  удалить файл, добавить ссылку на документ или осознанно перезафиксировать
  baseline отдельным коммитом с объяснением.
