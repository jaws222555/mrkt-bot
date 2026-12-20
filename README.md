# MRKT — personal offer flow

## Файлы
- `index.html` — webapp (новое: «Мои ордера», композер оффера для админа, тост, бэйджи).
- `bot/bot.py` — aiogram 3 + aiohttp API.
- `bot/requirements.txt`
- `bot/.env.example`

## Что настроить в `index.html` (блок **КОНФИГ**)
```js
const GIFT_ACCOUNT = 'MRKRTBank';   // приём подарков (топ-ап)
const BANK         = 'MRKTOFF_bank';// куда летит юзер по «Принять»
const BOT_API      = 'https://bot.example.com'; // URL твоего bot.py
const ADMIN_IDS    = [111111111];   // твой tg id (int)
```

## Что настроить в `.env` (бот)
Скопируй `.env.example` → `.env`, подставь:
- `BOT_TOKEN` — у @BotFather
- `WEBAPP_URL` — куда захостил `index.html` (https)
- `ADMIN_IDS` — список id админов через запятую

## Запуск бота
```bash
cd bot
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
set -a; source .env; set +a
python bot.py
```
Нужен https-реверс (nginx / caddy) перед портом 8080, т.к. Telegram WebApp бьёт только в https.

## Поток
1. Юзер жмёт /start → он в БД.
2. Админ в webapp → вкладка **Ордера** → жёлтый **+** → форма (username/подарок/сумма/⭐ или ◆) → **Отправить**.
3. Бот личкой шлёт карточку с кнопками «Открыть MRKT» и «Перейти к @MRKTOFF_bank».
4. Юзер открывает приложение → **Ордера → Мои ордера** → видит оффер → **Принять** → летит в @MRKTOFF_bank, оффер помечается accepted, админу прилетает подтверждение.

## Если бота ещё нет (`BOT_API` пустой)
Композер падает в fallback — `tg.sendData(...)` → бот ловит хендлером `F.web_app_data`. Но inbox «Мои ордера» без сервера не подтянется — кэш только локальный у админа.
