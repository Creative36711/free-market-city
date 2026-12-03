## Mission / Task

- Mission and criterion version:
- Task / covers:
- Base SHA / tested HEAD SHA:

## What changed

Одно-два предложения о наблюдаемом результате. Без соседнего cleanup.

## Scope

- Allowed paths:
- Anything outside Scope: no / explain:

## Acceptance evidence

- Declared cost/risk gate:
- Commands, exit codes and relevant output:
- CI run:
- Artifacts / screenshots / SHA-256:
- Not run and why:

## Risk checks

- [ ] Tests were added or strengthened where behavior changed; none were weakened/skipped.
- [ ] `git diff --check` and local static checks pass.
- [ ] No secrets, personal paths, `.env`, local DB or large generated artifacts.
- [ ] Rollback is described.
- [ ] Economy: idempotency, atomicity, conservation, fees/rounding and concurrent tests covered (if applicable).
- [ ] Security: server-side auth, replay/expiry, secret redaction and independent review covered (if applicable).
- [ ] DB: fresh install + upgrade path covered (if applicable).
- [ ] UI: desktop/mobile visual evidence attached (if applicable).
- [ ] External/paid/real-money action was not run without explicit owner approval.

## Rollback

Как безопасно отключить или откатить изменение.