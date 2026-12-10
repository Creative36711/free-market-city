# <MISSION-ID> · <вертикальный результат>

Статус: Draft · владелец: <кто> · версия критерия: 1

## Намерение

Один наблюдаемый результат для игрока/оператора/следующей миссии.

## Контекст и зависимости

- Base SHA:
- Принятые предыдущие миссии:
- Внешние prerequisites:
- Нужен независимый reviewer: да/нет; специализация:

## Инварианты

Свойства, которые нельзя нарушить. Не смешивать с выбранной библиотекой.

## Критерии приёмки

| Метка | Наблюдаемый результат | Команда/действие | Negative case |
|---|---|---|---|
| c1 | | | |
| c2 | | | |

`not run` не равен pass. Mock не заменяет критерий, где назван реальный путь.

## Не входит

Явный список соседних возможностей.

## Scope

Разрешённые пути:

Запрещённые пути/изменения:

## Cost / Risk gate

```text
cost: local-fast | local-full | external
risk: normal | economy | security | data-migration | paid
reason:
minimum commands:
external approval (if needed):
```

## Репетиция оракула (обязательный preflight до выдачи `K1…Kn`)

| Criterion / Check | Owner Card | Executable Command / Check | Fixture / Precondition | Negative Input | Verdict (`ready-now \| future-card-ready \| blocked`) |
|---|---|---|---|---|---|
| c1 | | | | | |

Выдача карточек `K1…Kn` запрещена, если хотя бы один пункт имеет статус `blocked`.

## Карточки

| ID | Covers | Depends on | Scope | Acceptance | Owner |
|---|---|---|---|---|---|
| B0 | preflight | — | read-only / rehearsal | Репетиция оракула | `Reviewer` / runner |
| K1 | c1 | B0 | | | |
| A1 | all | K1 | read-only/evidence | независимое воспроизведение | `Auditor` (cross-family) |

### Контекст и визуал карточки (`FMC-D-029`)

```json
{
  "context_files": ["packages/db/README.md", "docs/architecture/LEDGER-BLUEPRINT.md"],
  "visual_paths": ["apps/web/public/icons/diner.png"],
  "visual_refs": ["docs/art/references/02-building-diner.png", "docs/art/STYLE-CARD.md"],
  "placeholder": false
}
```

- `context_files` — **read set**: только эти файлы попадают в промпт исполнителя.
  Чем меньше список, тем дешевле миссия; хлам на диске не читается автоматически.
- `skill_candidates` — необязательное поле **ответа** исполнителя (не манифеста):
  обнаруженные факты среды для инбокса скиллов. Захват бесплатный, оформление —
  отдельная дешёвая карточка по повторению (`SKILLS.md`, `FMC-D-030`).
- `visual_paths` — поставляемые визуальные артефакты. Если они есть, обязательны
  либо `visual_refs` (локальные файлы-якоря), либо `"placeholder": true`.
  Валидация отвергает карточку без обоих — визуальная работа «наугад» запрещена.

Проверка покрытия до старта: каждый критерий имеет карточку реализации и аудита;
каждая карточка ссылается только на существующие критерии.

## Финальный оракул

Проверка интегрированного merge SHA в чистом checkout. Команды, rc, fixtures,
визуальные/внешние prerequisites, миграции и evidence. После приёмки `Reviewer`
цикл жёстко останавливается и ждёт подтверждения Владельца.

## Rollback

Как отключить/откатить без потери денег, данных и чужих изменений.

---

# <TASK-ID> · <одна связная правка>

```text
Mission / version:
Attempt (1..3):
Covers:
Depends on:
Intent:
Allowed paths:
Forbidden paths:
Acceptance commands + expected result:
Cost / Risk:
Evidence required:
Rollback:
```

## Отчёт исполнителя

```text
Base SHA / HEAD SHA:
Attempt (1..3):
Declared and actual gate:
Commands + rc + relevant output:
Changed files:
Artifacts + sha256:
Not run + reason:
Feedback to Reviewer (question / proposal / dispute, optional):
Residual risk:
PR:
```