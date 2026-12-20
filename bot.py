"""
MRKT bot — личный оффер от админа конкретному юзеру.

Поток:
  1. /start у юзера → он попадает в БД (users).
  2. Админ в webapp жмёт «+» → форма → POST /api/offer (подпись initData).
  3. Бот ищет юзера по username, пишет ему личкой + сохраняет оффер.
  4. Юзер открывает webapp → «Мои ордера» дергает GET /api/my_offers → карточка.
  5. Жмёт «Принять» → POST /api/accept → редирект на @MRKTOFF_bank.
"""
import os, json, hmac, hashlib, time, sqlite3, asyncio, logging
from pathlib import Path
from urllib.parse import parse_qsl

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).with_name('.env'))
except ImportError:
    pass

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import (
    Message, WebAppInfo, InlineKeyboardButton, InlineKeyboardMarkup,
    KeyboardButton, ReplyKeyboardMarkup,
)
from aiohttp import web

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
log = logging.getLogger('mrkt')

BOT_TOKEN  = os.environ['BOT_TOKEN']
WEBAPP_URL = os.environ['WEBAPP_URL']           # https://your-tunnel-domain/
BANK       = os.environ.get('BANK', 'MRKTOFF_bank')
ADMIN_IDS  = {int(x) for x in os.environ.get('ADMIN_IDS', '').split(',') if x.strip()}
DB_PATH    = os.environ.get('DB_PATH', 'mrkt.db')
PORT       = int(os.environ.get('PORT', '8080'))
# index.html лежит рядом с папкой bot/ — ../index.html по умолчанию
INDEX_HTML = Path(os.environ.get(
    'INDEX_HTML', str(Path(__file__).resolve().parent.parent / 'index.html')))

bot = Bot(BOT_TOKEN)
dp  = Dispatcher()

# ---------- DB ----------
USERS_COLS  = {'tg_id','username','first_name','added_at'}
OFFERS_COLS = {'id','from_tg_id','to_tg_id','to_username','slug','gift_name','gift_link',
               'amount','currency','status','created_at','accepted_at'}

def _migrate(c: sqlite3.Connection, table: str, want: set[str]) -> None:
    try:
        have = {row[1] for row in c.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.OperationalError:
        have = set()
    if have and not want.issubset(have):
        log.warning('%s schema outdated (%s), dropping and recreating', table, have)
        c.execute(f"DROP TABLE IF EXISTS {table}")

def db() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH)
    _migrate(c, 'users',  USERS_COLS)
    _migrate(c, 'offers', OFFERS_COLS)
    c.executescript("""
      CREATE TABLE IF NOT EXISTS users(
        tg_id INTEGER PRIMARY KEY,
        username TEXT,
        first_name TEXT,
        added_at INTEGER
      );
      CREATE INDEX IF NOT EXISTS idx_users_username ON users(username COLLATE NOCASE);
      CREATE TABLE IF NOT EXISTS offers(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        from_tg_id INTEGER,
        to_tg_id INTEGER,
        to_username TEXT,
        slug TEXT,
        gift_name TEXT,
        gift_link TEXT,
        amount REAL,
        currency TEXT,
        status TEXT DEFAULT 'pending',
        created_at INTEGER,
        accepted_at INTEGER
      );
      CREATE INDEX IF NOT EXISTS idx_offers_to ON offers(to_tg_id, status);
    """)
    c.commit()
    return c

# ---------- initData verification ----------
def verify_init_data(init_data: str) -> dict | None:
    if not init_data:
        return None
    parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    received = parsed.pop('hash', None)
    if not received:
        return None
    data_check = '\n'.join(f'{k}={v}' for k, v in sorted(parsed.items()))
    secret = hmac.new(b'WebAppData', BOT_TOKEN.encode(), hashlib.sha256).digest()
    calc = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc, received):
        return None
    try:
        if time.time() - int(parsed.get('auth_date', '0') or '0') > 86400:
            return None
    except ValueError:
        return None
    try:
        user = json.loads(parsed.get('user', '{}'))
    except json.JSONDecodeError:
        return None
    return user if user.get('id') else None

# ---------- bot handlers ----------
@dp.message(CommandStart())
async def cmd_start(m: Message):
    with db() as c:
        c.execute(
            "INSERT INTO users(tg_id, username, first_name, added_at) VALUES(?,?,?,?) "
            "ON CONFLICT(tg_id) DO UPDATE SET username=excluded.username, first_name=excluded.first_name",
            (m.from_user.id, (m.from_user.username or '').lower(),
             m.from_user.first_name or '', int(time.time())),
        )
    kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text='🎁 Open MRKT', web_app=WebAppInfo(url=WEBAPP_URL))]],
        resize_keyboard=True,
    )
    await m.answer(
        '👋 <b>Welcome to MRKT</b> — the Telegram gifts marketplace.\n\n'
        '🎁 Buy, sell and swap Telegram gifts for <b>⭐ Stars</b> and <b>💎 TON</b>.\n'
        '🔒 Every deal goes through our guarantor — no scams, no middlemen.\n'
        '⚡ Instant deposits and withdrawals, 24/7.\n'
        '📨 Personal offers from the team land right in your <b>My Orders</b> tab.\n\n'
        '📚 <b>How it works</b>\n'
        '1. Open the app with the button below.\n'
        '2. Browse the catalogue, place an order or accept an offer.\n'
        '3. Confirm the deal — the gift is delivered automatically.\n\n'
        '💬 Support: @mrkt_support\n'
        '📣 Channel: @mrkt\n\n'
        'Tap <b>🎁 Open MRKT</b> below to get started.',
        parse_mode='HTML', reply_markup=kb, disable_web_page_preview=True,
    )

@dp.message(F.web_app_data)
async def wad(m: Message):
    # fallback: композер шлёт через tg.sendData
    try:
        payload = json.loads(m.web_app_data.data)
    except Exception:
        return
    if payload.get('type') != 'offer' or m.from_user.id not in ADMIN_IDS:
        return
    ok, err = await create_and_send_offer(m.from_user.id, payload)
    await m.answer('✅ Оффер отправлен.' if ok else f'⚠ {err}')

# ---------- core: create + send ----------
import re
_GIFT_RE = re.compile(r'(?:t\.me/nft/|nft\.fragment\.com/gift/)([A-Za-z0-9]+)-(\d+)', re.I)

def parse_gift_link(url: str) -> tuple[str, str]:
    """Возвращает (slug, gift_num) если ссылка узнаваема, иначе ('','')."""
    if not url: return '', ''
    m = _GIFT_RE.search(url)
    if not m: return '', ''
    return m.group(1).lower(), m.group(2)

async def create_and_send_offer(from_id: int, p: dict) -> tuple[bool, str]:
    username  = (p.get('to_username') or '').lstrip('@').lower()
    name      = (p.get('gift_name') or '').strip()
    gift_link = (p.get('gift_link') or '').strip()
    try:
        amount = float(p.get('amount'))
    except (TypeError, ValueError):
        return False, 'bad amount'
    currency = p.get('currency')
    if currency not in ('stars', 'gram'):
        return False, 'bad currency'
    if not username:  return False, 'нет username'
    if not name:      return False, 'нет названия подарка'
    if amount <= 0:   return False, 'нет суммы'

    slug, _ = parse_gift_link(gift_link)

    with db() as c:
        row = c.execute(
            "SELECT tg_id FROM users WHERE username = ? COLLATE NOCASE", (username,)
        ).fetchone()
        if not row:
            return False, f'юзер @{username} не найден (пусть сначала напишет /start боту)'
        to_id = row[0]
        cur = c.execute(
            "INSERT INTO offers(from_tg_id,to_tg_id,to_username,slug,gift_name,gift_link,"
            "amount,currency,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (from_id, to_id, username, slug, name, gift_link, amount, currency, int(time.time())),
        )
        offer_id = cur.lastrowid

    cur_ic  = '◆' if currency == 'gram' else '⭐'
    cur_txt = 'GRAM' if currency == 'gram' else 'Stars'
    link_block = f'\n🔗 <a href="{gift_link}">Посмотреть подарок</a>\n' if gift_link else ''
    text = (
        f'🎁 <b>Новый персональный оффер</b>\n\n'
        f'Подарок: <b>{name}</b>\n'
        f'Сумма: <b>{amount} {cur_ic} {cur_txt}</b>'
        f'{link_block}\n'
        f'Открой «Мои офферы» в приложении, чтобы принять.'
    )
    kb_rows = [
        [InlineKeyboardButton(text='📨 Открыть MRKT', web_app=WebAppInfo(url=WEBAPP_URL))],
        [InlineKeyboardButton(text=f'✈ Перейти к @{BANK}', url=f'https://t.me/{BANK}')],
    ]
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
    try:
        await bot.send_message(to_id, text, parse_mode='HTML', reply_markup=kb,
                               disable_web_page_preview=False)
    except Exception as e:
        log.warning('send fail %s: %s', to_id, e)
        return False, f'не удалось написать юзеру: {e}'
    log.info('offer #%s → @%s (tg_id=%s): %s %s %s', offer_id, username, to_id, name, amount, currency)
    return True, ''

# ---------- HTTP ----------
CORS = {
    'Access-Control-Allow-Origin':  '*',
    'Access-Control-Allow-Headers': 'Content-Type, X-Init-Data',
    'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
}

@web.middleware
async def cors_mw(req: web.Request, handler):
    if req.method == 'OPTIONS':
        return web.Response(headers=CORS)
    try:
        resp = await handler(req)
    except web.HTTPException as e:
        for k, v in CORS.items(): e.headers[k] = v
        raise
    for k, v in CORS.items(): resp.headers[k] = v
    return resp

async def api_offer(req: web.Request):
    user = verify_init_data(req.headers.get('X-Init-Data', ''))
    if not user:
        return web.json_response({'ok': False, 'error': 'bad init_data'}, status=401)
    if user['id'] not in ADMIN_IDS:
        return web.json_response({'ok': False, 'error': 'доступ только админу'}, status=403)
    try:
        payload = await req.json()
    except Exception:
        return web.json_response({'ok': False, 'error': 'bad json'}, status=400)
    ok, err = await create_and_send_offer(user['id'], payload)
    status = 200 if ok else 400
    return web.json_response({'ok': ok, 'error': err}, status=status)

async def api_my_offers(req: web.Request):
    user = verify_init_data(req.headers.get('X-Init-Data', ''))
    if not user:
        return web.json_response({'ok': False, 'error': 'bad init_data'}, status=401)
    with db() as c:
        rows = c.execute(
            "SELECT id, slug, gift_name, gift_link, amount, currency, status, created_at "
            "FROM offers WHERE to_tg_id = ? ORDER BY id DESC LIMIT 200",
            (user['id'],),
        ).fetchall()
    offers = [{
        'id': r[0], 'slug': r[1], 'gift_name': r[2], 'gift_link': r[3],
        'amount': r[4], 'currency': r[5],
        'status': r[6], 'created_at': r[7],
    } for r in rows]
    return web.json_response({'ok': True, 'offers': offers})

async def api_accept(req: web.Request):
    user = verify_init_data(req.headers.get('X-Init-Data', ''))
    if not user:
        return web.json_response({'ok': False, 'error': 'bad init_data'}, status=401)
    try:
        body = await req.json()
    except Exception:
        return web.json_response({'ok': False, 'error': 'bad json'}, status=400)
    oid = body.get('offer_id')
    if not isinstance(oid, int):
        try: oid = int(oid)
        except (TypeError, ValueError):
            return web.json_response({'ok': False, 'error': 'bad offer_id'}, status=400)
    with db() as c:
        row = c.execute(
            "SELECT from_tg_id, gift_name, amount, currency FROM offers "
            "WHERE id = ? AND to_tg_id = ? AND status = 'pending'",
            (oid, user['id']),
        ).fetchone()
        if not row:
            return web.json_response({'ok': False, 'error': 'not found'}, status=404)
        c.execute(
            "UPDATE offers SET status='accepted', accepted_at=? WHERE id=?",
            (int(time.time()), oid),
        )
    from_id, name, amount, currency = row
    cur_ic = '◆' if currency == 'gram' else '⭐'
    uname = user.get('username') or user.get('first_name') or f'id{user["id"]}'
    try:
        await bot.send_message(
            from_id,
            f'✅ Юзер @{uname} принял оффер #{oid}\n'
            f'Подарок: <b>{name}</b> · <b>{amount} {cur_ic}</b>',
            parse_mode='HTML',
        )
    except Exception as e:
        log.warning('notify admin fail: %s', e)
    return web.json_response({'ok': True, 'bank': BANK})

async def health(req: web.Request):
    return web.json_response({'ok': True, 'ts': int(time.time())})

async def serve_index(req: web.Request):
    if INDEX_HTML.is_file():
        return web.FileResponse(INDEX_HTML, headers={'Cache-Control':'no-cache'})
    return web.Response(status=404, text=f'index.html not found at {INDEX_HTML}')

async def api_whoami(req: web.Request):
    user = verify_init_data(req.headers.get('X-Init-Data', ''))
    if not user:
        return web.json_response({'ok': False, 'is_admin': False}, status=401)
    return web.json_response({
        'ok': True,
        'id': user['id'],
        'username': user.get('username'),
        'is_admin': user['id'] in ADMIN_IDS,
    })

# ---------- main ----------
async def main():
    db().close()
    app = web.Application(middlewares=[cors_mw])
    app.router.add_post('/api/offer', api_offer)
    app.router.add_get ('/api/my_offers', api_my_offers)
    app.router.add_post('/api/accept', api_accept)
    app.router.add_get ('/api/whoami', api_whoami)
    app.router.add_get ('/health', health)
    app.router.add_get ('/',           serve_index)
    app.router.add_get ('/index.html', serve_index)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '0.0.0.0', PORT)
    await site.start()
    log.info('HTTP up on :%d', PORT)
    log.info('admins: %s, bank: @%s, webapp: %s', ADMIN_IDS, BANK, WEBAPP_URL)
    try:
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await bot.session.close()

if __name__ == '__main__':
    asyncio.run(main())
