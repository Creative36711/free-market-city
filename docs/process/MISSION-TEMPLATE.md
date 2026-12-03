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

## Карточки

| ID | Covers | Depends on | Scope | Acceptance | Owner |
|---|---|---|---|---|---|
| K1 | c1 | — | | | |
| A1 | all | K1 | read-only/evidence | независимое воспроизведение | reviewer |

Проверка покрытия до старта: каждый критерий имеет карточку; каждая карточка
ссылается только на существующие критерии.

## Финальный оракул

Проверка интегрированного merge SHA в чистом checkout. Команды, rc, fixtures,
визуальные/внешние prerequisites, миграции и evidence.

## Rollback

Как отключить/откатить без потери денег, данных и чужих изменений.

---

# <TASK-ID> · <одна связная правка>

```text
Mission / version:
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
Declared and actual gate:
Commands + rc + relevant output:
Changed files:
Artifacts + sha256:
Not run + reason:
Residual risk:
PR:
```