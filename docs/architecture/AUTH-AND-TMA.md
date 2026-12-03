# FreeMarket City · единая связка аккаунтов (Web + TMA) и локальный HTTPS

Статус: **принятое техническое решение Фазы 0 (`FMC-D-008`)**.

## 1. Единый аккаунт для Web и Telegram Mini App

Игрок должен заходить в одного и того же персонажа и один баланс как с
телефона (Telegram Mini App), так и с компьютера (браузер Web/PWA).

### Схема таблиц (для проектирования в M1 / M6)

- **`users` (`account_id UUID PRIMARY KEY`)** — игровая сущность персонажа,
  настройки языка (`en`/`ru`), статус и привязка к `Vault`/`Pocket`-счетам.
- **`auth_identities`** — независимые способы входа на один `account_id`:
  - `provider = 'telegram'` (`provider_uid = telegram_user_id`, уникальный индекс);
  - `provider = 'ton_wallet'` (в Фазе 5+ через TON Proof);
  - `provider = 'web_passkey' / 'email_otp'` (опционально для Web-входа).

### Сценарии входа и бесшовной привязки

1. **Первый вход через Telegram Mini App (основной поток):**
   - Клиент передаёт сырой `initData` из `window.Telegram.WebApp.initData`.
   - `apps/api` проверяет подпись `HMAC-SHA256` с помощью `BOT_TOKEN`, проверяет
     `auth_date` (`≤ 300 сек`) и пишет `hash` в Redis-ключ с TTL `300 сек` для
     защиты от повторного воспроизведения (`anti-replay`).
   - По `telegram_user_id` находится или создаётся `account_id`, выдаётся
     короткоживущая `HttpOnly; Secure; SameSite=Lax` cookie-сессия + CSRF/bearer-токен
     для WebSocket.
2. **Вход с ПК в тот же профиль:**
   - **Основной способ:** Telegram Login Widget в `apps/web` (привязан к тому же
     боту → совпадает `telegram_user_id` → тот же `account_id`).
   - **Запасной способ (если неудобно вводить Telegram в браузере):** в TMA
     игрок нажимает «Войти на ПК» и получает одноразовый 8-символьный код
     (TTL `120 сек` в Redis), который вводит на `apps/web` и получает привязанную
     браузерную сессию (подтверждаемую через уведомление в боте).
3. **Разработка на M1 (до M6):** локальный `dev-auth` (строго за флагом
   `NODE_ENV=development` и `ALLOW_DEV_AUTH=true`, запрещается на уровне старта
   приложения в `production`).

## 2. Локальный HTTPS для тестирования Telegram Mini App

Telegram клиент **блокирует `http://localhost`** и требует валидный HTTPS URL.
На этапе Фазы 3 (M6+) для локальной отладки TMA используется бесплатный
туннель без покупки домена на раннем этапе:

- **Cloudflare Quick Tunnel (`cloudflared`):**
  ```powershell
  cloudflared tunnel --url http://localhost:5173
  ```
- Vite (`apps/web`) проксирует `/api` и `/ws` на `apps/api` (`localhost:3001`),
  чтобы весь трафик шёл через один HTTPS origin без проблем с CORS и cookies.
- Выданный временный `https://*.trycloudflare.com` вставляется в `@BotFather`
  (или отдельного `@FreeMarketCityDevBot`) только на время локальной сессии.
