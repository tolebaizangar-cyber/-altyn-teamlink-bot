"""
Altyn TeamLink — справочник FTC-команд и миты. Сделано командой AltynGear #33423.

  🔢 Поиск команды по номеру      🏷 по названию      🌍 по стране
  📇 Контакты команд (Instagram, Telegram, почта) — команды сами добавляют свою карточку
  📊 Результаты сезона BIOBUZZ 2026–27, матчи со счётом, квоты на Central Asia
  🎥 Миты со ссылкой Google Meet: «Иду», напоминание за 30 минут
  💬 Поддержка: сообщения пересылаются администраторам

Запуск:  BOT_TOKEN=xxxx ADMIN_IDS=123456789 python bot.py   (подробно — README.md)
"""
import asyncio
import html
import json
import logging
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from telegram import (InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton,
                      ReplyKeyboardMarkup, Update)
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes,
                          ConversationHandler, MessageHandler, filters)

# ---------------------------------------------------------------- настройки
BASE = Path(__file__).parent
TOKEN = os.environ.get("BOT_TOKEN", "")
DB_PATH = os.environ.get("DB_PATH", str(BASE / "altyn.db"))
ADMIN_IDS = {int(x) for x in re.findall(r"\d+", os.environ.get("ADMIN_IDS", ""))}
TZ = timezone(timedelta(hours=5))          # Алматы / Астана
REMIND_BEFORE = timedelta(minutes=30)

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
log = logging.getLogger("altyn")

DATA = json.loads((BASE / "data.json").read_text(encoding="utf-8"))
NAMES: dict = DATA["names"]
EVENTS: list = DATA["events"]
SHORT = {"KZBUQ": "IQanat", "KZASQ1": "Астана", "KZALQ2": "Алматы", "KZAKQ1": "Актобе"}
MON = ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]
e = html.escape

# Кнопки главного меню
B_NUM, B_NAME, B_COUNTRY = "🔢 По номеру", "🏷 По названию", "🌍 По стране"
B_ADD, B_QUOTA, B_MEETS = "➕ Добавить свою команду", "🎟 Квоты", "🎥 Миты"
B_NEWMEET, B_SUPPORT = "🗓 Создать мит", "💬 Поддержка"
MENU = ReplyKeyboardMarkup(
    [[B_NUM, B_NAME], [B_COUNTRY, B_QUOTA], [B_MEETS, B_NEWMEET], [B_ADD, B_SUPPORT]],
    resize_keyboard=True, input_field_placeholder="Номер или название команды…")


def ddate(s: str) -> str:
    y, m, d = map(int, s.split("-"))
    return f"{d} {MON[m - 1]} {y}"


def team(n: str) -> str:
    return f"<b>{n}</b> {e(team_name(n))}"


# ---------------------------------------------------------------- база данных
def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS teams(
          number TEXT PRIMARY KEY, name TEXT, city TEXT, country TEXT,
          instagram TEXT, telegram TEXT, contact TEXT, about TEXT,
          owner_id INTEGER, updated INTEGER);
        CREATE TABLE IF NOT EXISTS meets(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          title TEXT, start_ts INTEGER, link TEXT, descr TEXT,
          host_id INTEGER, host_name TEXT, chat_id INTEGER, msg_id INTEGER,
          reminded INTEGER DEFAULT 0, started INTEGER DEFAULT 0, cancelled INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS rsvp(meet_id INTEGER, user_id INTEGER, name TEXT, PRIMARY KEY(meet_id, user_id));
        CREATE TABLE IF NOT EXISTS users(user_id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE IF NOT EXISTS support(admin_msg INTEGER PRIMARY KEY, user_id INTEGER);
        """)
        # стартовый список: все команды с регионалов сезона (Казахстан); контакты команды добавят сами
        c.executemany("INSERT OR IGNORE INTO teams(number,name,country) VALUES(?,?,?)",
                      [(n, nm, "Казахстан") for n, nm in NAMES.items()])
        c.execute("""UPDATE teams SET city='Талдыкорган', instagram='altyngear_ftc',
                     about='NIS Талдыкорган. Every Gear Matters ⚙️'
                     WHERE number='33423' AND instagram IS NULL""")


def remember_user(u):
    with db() as c:
        c.execute("INSERT INTO users(user_id,name) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET name=excluded.name",
                  (u.id, u.full_name))


def get_team(no: str):
    with db() as c:
        return c.execute("SELECT * FROM teams WHERE number=?", (no,)).fetchone()


def team_name(no: str) -> str:
    t = get_team(no)
    return (t["name"] if t else "") or NAMES.get(no, "")


# ---------------------------------------------------------------- справочник
def search_name(q: str):
    q = q.strip().lower()
    with db() as c:
        rows = c.execute("SELECT number,name,city FROM teams ORDER BY CAST(number AS INTEGER)").fetchall()
    exact = [r for r in rows if (r["name"] or "").lower() == q]
    return exact or [r for r in rows if q in (r["name"] or "").lower()][:15]


def countries():
    with db() as c:
        return c.execute("""SELECT country, COUNT(*) n FROM teams WHERE country IS NOT NULL AND country<>''
                            GROUP BY country ORDER BY n DESC""").fetchall()


def teams_in(country: str):
    with db() as c:
        return c.execute("""SELECT number,name,city FROM teams WHERE country=?
                            ORDER BY (instagram IS NULL AND telegram IS NULL AND contact IS NULL), CAST(number AS INTEGER)""",
                         (country,)).fetchall()


def quota_of(no: str):
    for ev in EVENTS:
        if any(r[1] == no and r[3].isdigit() for r in ev["st"]):
            return ev
    return None


def link_ig(v):
    v = v.strip().lstrip("@").replace("https://instagram.com/", "").replace("https://www.instagram.com/", "").strip("/")
    return f'<a href="https://instagram.com/{e(v)}">@{e(v)}</a>'


def link_tg(v):
    v = v.strip().lstrip("@").replace("https://t.me/", "").strip("/")
    return f'<a href="https://t.me/{e(v)}">@{e(v)}</a>'


def team_card(no: str) -> str:
    t = get_team(no)
    if not t:
        return f"Команда <b>{e(no)}</b> не найдена в справочнике. Если это ваша команда — нажмите «{B_ADD}»."
    place = ", ".join(x for x in (t["city"], t["country"]) if x)
    lines = [f"⚙️ <b>{e(t['name'] or '')}</b>  #{e(t['number'])}"]
    if place:
        lines.append(f"📍 {e(place)}")
    if t["about"]:
        lines += ["", e(t["about"])]
    lines += ["", "<b>Контакты</b>"]
    contacts = []
    if t["instagram"]:
        contacts.append("📸 Instagram: " + link_ig(t["instagram"]))
    if t["telegram"]:
        contacts.append("✈️ Telegram: " + link_tg(t["telegram"]))
    if t["contact"]:
        contacts.append("✉️ " + e(t["contact"]))
    lines += contacts or ["<i>Команда ещё не добавила контакты.</i>"]
    q = quota_of(no)
    played = [ev for ev in EVENTS if any(r[1] == no for r in ev["st"])]
    if played or q:
        lines += ["", "<b>Сезон BIOBUZZ</b>"]
        if q:
            lines.append(f"🎟 Квота на Central Asia ({e(SHORT.get(q['id'], q['n']))})")
        for ev in played:
            r = next(r for r in ev["st"] if r[1] == no)
            extra = " 🏆" if no in ev["win"] else " 🥈" if no in ev["fin"] else ""
            lines.append(f"• {e(SHORT.get(ev['id'], ev['n']))}: {r[0]} место из {len(ev['st'])}, W-L-T {r[4] or '—'}{extra}")
            aw = [a for a, tt in ev["aw"] if tt == no]
            if aw:
                lines.append("   🏅 " + ", ".join(e(re.sub(r" (\d)$", r" · \1 место", a)) for a in aw))
    return "\n".join(lines)


def card_kb(no: str, uid: int):
    t = get_team(no)
    rows = [[InlineKeyboardButton(f"⚔️ Матчи · {SHORT.get(ev['id'], ev['n'])}", callback_data=f"m:{no}:{ev['id']}")]
            for ev in EVENTS if any(r[1] == no for r in ev["st"])]
    if t and (t["owner_id"] is None or t["owner_id"] == uid or uid in ADMIN_IDS):
        rows.append([InlineKeyboardButton("✏️ Это моя команда — изменить контакты", callback_data=f"edit:{no}")])
    return InlineKeyboardMarkup(rows) if rows else None


async def send_card(msg, no: str, uid: int):
    await msg.reply_text(team_card(no), parse_mode=ParseMode.HTML, reply_markup=card_kb(no, uid),
                         disable_web_page_preview=True)


def match_lines(no: str, ev: dict) -> list:
    out = []
    for kind, ms in (("Квалификация", ev["q"]), ("Плей-офф", ev["p"])):
        mine = [m for m in ms if no in m[1] or no in m[2]]
        if not mine:
            continue
        out.append(f"\n<b>{kind}</b>")
        for lb, red, blue, rs, bs in mine:
            ours, theirs, s1, s2 = (red, blue, rs, bs) if no in red else (blue, red, bs, rs)
            mark = "✅" if s1 > s2 else "❌" if s1 < s2 else "➖"
            partner = [t for t in ours if t != no]
            pt = f"с {e(team_name(partner[0]))}" if partner else ""
            vs = " + ".join(e(team_name(t)) for t in theirs)
            out.append(f"{mark} {e(lb)}: <b>{s1}:{s2}</b> {pt} против {vs}")
    if ev.get("noq"):
        out.append("\n<i>Счёт квалификации на этом этапе недоступен.</i>")
    return out


def quota_text() -> str:
    lines = ["🎟 <b>Квоты на Kazakhstan Central Asia Championship</b>", "18–21 февраля 2027", ""]
    total = 0
    for ev in EVENTS:
        got = [r[1] for r in ev["st"] if r[3].isdigit()]
        total += len(got)
        lines.append(f"<b>{e(ev['n'])}</b>")
        lines += [f"  • {team(n)}" for n in got]
        lines.append("")
    lines.insert(2, f"Всего прошли: <b>{total}</b> команд\n")
    return "\n".join(lines)


# ---------------------------------------------------------------- старт и меню
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    remember_user(update.effective_user)
    ctx.user_data["mode"] = None
    with db() as c:
        n = c.execute("SELECT COUNT(*) FROM teams").fetchone()[0]
        nc = c.execute("SELECT COUNT(*) FROM teams WHERE instagram IS NOT NULL OR telegram IS NOT NULL OR contact IS NOT NULL").fetchone()[0]
    await update.effective_message.reply_text(
        "⚙️ <b>Altyn TeamLink</b> — справочник FTC-команд\n\n"
        f"В базе <b>{n}</b> команд, у <b>{nc}</b> есть контакты.\n"
        "Находите команды для скриммеджей, альянсов и обмена опытом, смотрите результаты сезона "
        "и собирайтесь на миты.\n\n"
        "Выберите способ поиска 👇 или просто отправьте номер команды.",
        parse_mode=ParseMode.HTML, reply_markup=MENU)


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg, u = update.message, update.effective_user
    if update.effective_chat.type != "private":
        return
    remember_user(u)
    t = (msg.text or "").strip()
    mode = ctx.user_data.get("mode")

    if t == B_NUM:
        ctx.user_data["mode"] = "num"
        await msg.reply_text("Отправьте номер команды, например <code>33423</code>", parse_mode=ParseMode.HTML)
        return
    if t == B_NAME:
        ctx.user_data["mode"] = "name"
        await msg.reply_text("Отправьте название команды или его часть, например <code>Altyn</code>", parse_mode=ParseMode.HTML)
        return
    if t == B_COUNTRY:
        ctx.user_data["mode"] = None
        cs = countries()
        kb = [[InlineKeyboardButton(f"{r['country']} · {r['n']}", callback_data=f"c:{r['country'][:40]}")] for r in cs[:30]]
        await msg.reply_text("Выберите страну:", reply_markup=InlineKeyboardMarkup(kb))
        return
    if t == B_QUOTA:
        await msg.reply_text(quota_text(), parse_mode=ParseMode.HTML)
        return
    if t == B_MEETS:
        await send_meet_list(msg, upcoming_meets(), "Ближайших митов нет. Создайте: «🗓 Создать мит»")
        return
    if t == B_SUPPORT:
        ctx.user_data["mode"] = "support"
        await msg.reply_text("💬 Напишите вопрос или предложение одним сообщением — я передам администраторам. "
                             "Ответ придёт сюда же.\n\n/cancel — отмена")
        return

    if mode == "support":
        ctx.user_data["mode"] = None
        if not ADMIN_IDS:
            await msg.reply_text("Поддержка пока не настроена. Попробуйте позже.")
            return
        for aid in ADMIN_IDS:
            try:
                fwd = await ctx.bot.send_message(
                    aid, f"💬 <b>Поддержка</b> от {e(u.full_name)} (@{e(u.username or '—')}, id {u.id}):\n\n{e(t)}\n\n"
                         "<i>Ответьте на это сообщение (reply), и ответ уйдёт пользователю.</i>",
                    parse_mode=ParseMode.HTML)
                with db() as c:
                    c.execute("INSERT OR REPLACE INTO support VALUES(?,?)", (fwd.message_id, u.id))
            except (Forbidden, BadRequest):
                pass
        await msg.reply_text("Спасибо! Сообщение отправлено ✅", reply_markup=MENU)
        return

    # ответ администратора на обращение
    if u.id in ADMIN_IDS and msg.reply_to_message:
        with db() as c:
            r = c.execute("SELECT user_id FROM support WHERE admin_msg=?", (msg.reply_to_message.message_id,)).fetchone()
        if r:
            ok = await safe_send(ctx.bot, r["user_id"], f"💬 <b>Ответ поддержки:</b>\n\n{e(t)}")
            await msg.reply_text("Ответ отправлен ✅" if ok else "Не удалось доставить: пользователь заблокировал бота.")
            return

    # поиск
    if mode == "name" and not t.lstrip("#").isdigit():
        await name_results(msg, t, u.id)
        return
    if t.lstrip("#").isdigit():
        no = t.lstrip("#")
        if get_team(no):
            await send_card(msg, no, u.id)
        else:
            await msg.reply_text(f"Команды #{e(no)} пока нет в справочнике.\nЕсли это ваша команда — нажмите «{B_ADD}».",
                                 parse_mode=ParseMode.HTML)
        return
    await name_results(msg, t, u.id)


async def name_results(msg, q, uid):
    rows = search_name(q)
    if not rows:
        await msg.reply_text("Ничего не нашёл 🤔 Попробуйте часть названия или номер команды.")
        return
    if len(rows) == 1:
        await send_card(msg, rows[0]["number"], uid)
        return
    kb = [[InlineKeyboardButton(f"#{r['number']} {r['name']}" + (f" · {r['city']}" if r["city"] else ""),
                                callback_data=f"t:{r['number']}")] for r in rows]
    await msg.reply_text(f"Нашёл {len(rows)}:", reply_markup=InlineKeyboardMarkup(kb))


async def cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data.clear()
    await update.message.reply_text("Отменено.", reply_markup=MENU if update.effective_chat.type == "private" else None)
    return ConversationHandler.END


# ---------------------------------------------------------------- добавить / изменить команду
A_NUM, A_NAME, A_CITY, A_COUNTRY, A_IG, A_TG, A_CONTACT, A_ABOUT = range(10, 18)
SKIP = "Пропустить ➡️"
SKIP_KB = ReplyKeyboardMarkup([[SKIP], ["/cancel"]], resize_keyboard=True, one_time_keyboard=True)


async def add_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        await update.effective_message.reply_text("Добавлять команду можно в личке с ботом.")
        return ConversationHandler.END
    ctx.user_data["team"] = {}
    await update.effective_message.reply_text("➕ <b>Карточка команды</b>\n\nШаг 1/8. Номер команды FTC:",
                                              parse_mode=ParseMode.HTML, reply_markup=ReplyKeyboardMarkup([["/cancel"]], resize_keyboard=True))
    return A_NUM


async def edit_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    no = q.data.split(":")[1]
    if update.effective_chat.type != "private":
        await q.message.reply_text("Изменить карточку можно в личке с ботом.")
        return ConversationHandler.END
    return await ask_name_after_number(q.message, ctx, no, q.from_user.id)


async def add_num(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    no = update.message.text.strip().lstrip("#")
    if not re.fullmatch(r"\d{2,6}", no):
        await update.message.reply_text("Номер — это цифры, например 33423")
        return A_NUM
    return await ask_name_after_number(update.message, ctx, no, update.effective_user.id)


async def ask_name_after_number(msg, ctx, no, uid):
    t = get_team(no)
    if t and t["owner_id"] not in (None, uid) and uid not in ADMIN_IDS:
        await msg.reply_text(f"Карточку команды #{no} уже ведёт другой участник. Если это ошибка — напишите в «{B_SUPPORT}».",
                             reply_markup=MENU)
        return ConversationHandler.END
    ctx.user_data["team"] = {"number": no, "old": dict(t) if t else {}}
    cur = t["name"] if t and t["name"] else ""
    await msg.reply_text(f"Шаг 2/8. Название команды{f' (сейчас: {cur})' if cur else ''}:",
                         reply_markup=SKIP_KB if cur else ReplyKeyboardMarkup([["/cancel"]], resize_keyboard=True))
    return A_NAME


def _val(ctx, key, text):
    old = ctx.user_data["team"]["old"].get(key)
    ctx.user_data["team"][key] = old if text == SKIP else (None if text == "-" else text.strip()[:300])


async def add_name(update, ctx):
    if update.message.text == SKIP and not ctx.user_data["team"]["old"].get("name"):
        await update.message.reply_text("Название обязательно 🙂")
        return A_NAME
    _val(ctx, "name", update.message.text)
    await update.message.reply_text("Шаг 3/8. Город:", reply_markup=SKIP_KB)
    return A_CITY


async def add_city(update, ctx):
    _val(ctx, "city", update.message.text)
    await update.message.reply_text("Шаг 4/8. Страна:", reply_markup=ReplyKeyboardMarkup(
        [["Казахстан", "Кыргызстан", "Узбекистан"], [SKIP]], resize_keyboard=True, one_time_keyboard=True))
    return A_COUNTRY


async def add_country(update, ctx):
    _val(ctx, "country", update.message.text)
    await update.message.reply_text("Шаг 5/8. Instagram команды (например @altyngear_ftc). «-» — убрать:", reply_markup=SKIP_KB)
    return A_IG


async def add_ig(update, ctx):
    _val(ctx, "instagram", update.message.text)
    await update.message.reply_text("Шаг 6/8. Telegram для связи (канал или контакт капитана, например @username):", reply_markup=SKIP_KB)
    return A_TG


async def add_tg(update, ctx):
    _val(ctx, "telegram", update.message.text)
    await update.message.reply_text("Шаг 7/8. Другой контакт — почта или сайт (без личных номеров телефонов):", reply_markup=SKIP_KB)
    return A_CONTACT


async def add_contact(update, ctx):
    _val(ctx, "contact", update.message.text)
    await update.message.reply_text("Шаг 8/8. Пара слов о команде: школа, чем гордитесь, кого ищете (скриммеджи, альянс…):", reply_markup=SKIP_KB)
    return A_ABOUT


async def add_about(update, ctx):
    _val(ctx, "about", update.message.text)
    d = ctx.user_data.pop("team")
    u = update.effective_user
    owner = d["old"].get("owner_id") or u.id
    with db() as c:
        c.execute("""INSERT INTO teams(number,name,city,country,instagram,telegram,contact,about,owner_id,updated)
                     VALUES(?,?,?,?,?,?,?,?,?,?)
                     ON CONFLICT(number) DO UPDATE SET name=excluded.name,city=excluded.city,country=excluded.country,
                     instagram=excluded.instagram,telegram=excluded.telegram,contact=excluded.contact,about=excluded.about,
                     owner_id=excluded.owner_id,updated=excluded.updated""",
                  (d["number"], d.get("name"), d.get("city"), d.get("country"), d.get("instagram"), d.get("telegram"),
                   d.get("contact"), d.get("about"), owner, int(datetime.now(TZ).timestamp())))
    await update.message.reply_text("Готово! Карточка сохранена ✅", reply_markup=MENU)
    await send_card(update.message, d["number"], u.id)
    for aid in ADMIN_IDS - {u.id}:
        await safe_send(ctx.bot, aid, f"📝 {e(u.full_name)} обновил(а) карточку команды {team(d['number'])}. Удалить: /delteam {d['number']}")
    return ConversationHandler.END


async def delteam_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS:
        return
    if not ctx.args:
        await update.message.reply_text("Формат: /delteam 12345 — очистит контакты и владельца карточки")
        return
    with db() as c:
        c.execute("UPDATE teams SET instagram=NULL,telegram=NULL,contact=NULL,about=NULL,owner_id=NULL WHERE number=?", (ctx.args[0],))
    await update.message.reply_text("Карточка очищена.")


# ---------------------------------------------------------------- миты
TITLE, WHEN, LINK = range(3)


def parse_when(s: str):
    """'20.12 19:00', '20.12.2026 19:00', 'завтра 18:30', 'сегодня 20:00'."""
    s = s.strip().lower().replace("в ", " ")
    now = datetime.now(TZ)
    m = re.match(r"(сегодня|завтра)\s+(\d{1,2})[:.](\d{2})$", s)
    if m:
        day = now + timedelta(days=1 if m[1] == "завтра" else 0)
        dt = day.replace(hour=int(m[2]), minute=int(m[3]), second=0, microsecond=0)
    else:
        m = re.match(r"(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\s+(\d{1,2})[:.](\d{2})$", s)
        if not m:
            return None
        y = int(m[3]) if m[3] else now.year
        if y < 100:
            y += 2000
        try:
            dt = datetime(y, int(m[2]), int(m[1]), int(m[4]), int(m[5]), tzinfo=TZ)
        except ValueError:
            return None
        if not m[3] and dt < now - timedelta(days=1):
            dt = dt.replace(year=y + 1)
    return dt if dt > now - timedelta(minutes=5) else None


async def meet_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    remember_user(update.effective_user)
    ctx.user_data["meet"] = {}
    await update.effective_message.reply_text(
        "Создаём мит 🎥\n\n<b>Шаг 1/3.</b> Как назовём встречу?\nНапример: <i>Разбор автономки BIOBUZZ</i>\n\n/cancel — отмена",
        parse_mode=ParseMode.HTML)
    return TITLE


async def meet_title(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["meet"]["title"] = update.message.text.strip()[:100]
    await update.message.reply_text(
        "<b>Шаг 2/3.</b> Когда? Время по Алматы/Астане.\n"
        "Например: <code>20.12 19:00</code> или <code>завтра 18:30</code>", parse_mode=ParseMode.HTML)
    return WHEN


async def meet_when(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    dt = parse_when(update.message.text)
    if not dt:
        await update.message.reply_text("Не понял дату или она уже прошла. Формат: 20.12 19:00 или завтра 18:30")
        return WHEN
    ctx.user_data["meet"]["start"] = int(dt.timestamp())
    await update.message.reply_text(
        "<b>Шаг 3/3.</b> Пришлите ссылку на звонок.\n"
        "Создать звонок: https://meet.google.com/new — потом скопируйте ссылку сюда.\n"
        "Если ссылки пока нет, отправьте «-», добавите позже командой /link.",
        parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    return LINK


async def meet_link(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    t = update.message.text.strip()
    link = ""
    if t != "-":
        if not re.match(r"^https://\S+$", t):
            await update.message.reply_text("Ссылка должна начинаться с https:// — или отправьте «-».")
            return LINK
        link = t
    m = ctx.user_data.pop("meet")
    u = update.effective_user
    with db() as c:
        cur = c.execute("INSERT INTO meets(title,start_ts,link,host_id,host_name,chat_id) VALUES(?,?,?,?,?,?)",
                        (m["title"], m["start"], link, u.id, u.full_name, update.effective_chat.id))
        mid = cur.lastrowid
        c.execute("INSERT OR IGNORE INTO rsvp VALUES(?,?,?)", (mid, u.id, u.full_name))
    sent = await update.message.reply_text(meet_card(mid), parse_mode=ParseMode.HTML,
                                           reply_markup=meet_kb(mid), disable_web_page_preview=True)
    with db() as c:
        c.execute("UPDATE meets SET msg_id=? WHERE id=?", (sent.message_id, mid))
    await update.message.reply_text(
        f"Готово! Мит №{mid} создан ✅\nПерешлите карточку выше в чат команды — участники отметятся кнопкой «Иду» "
        f"и получат напоминание за 30 минут.",
        reply_markup=MENU if update.effective_chat.type == "private" else None)
    return ConversationHandler.END


async def meet_cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data.pop("meet", None)
    await update.message.reply_text("Создание мита отменено.")
    return ConversationHandler.END


def get_meet(mid: int):
    with db() as c:
        m = c.execute("SELECT * FROM meets WHERE id=?", (mid,)).fetchone()
        going = c.execute("SELECT name FROM rsvp WHERE meet_id=?", (mid,)).fetchall()
    return m, [g["name"] for g in going]


def meet_card(mid: int) -> str:
    m, going = get_meet(mid)
    dt = datetime.fromtimestamp(m["start_ts"], TZ)
    status = "❌ <b>ОТМЕНЁН</b>\n" if m["cancelled"] else ""
    lines = [f"{status}🎥 <b>{e(m['title'])}</b>",
             f"🗓 {dt.day} {MON[dt.month - 1]}, {dt:%H:%M} (время Алматы)",
             f"👤 Ведущий: {e(m['host_name'])}",
             f"🔗 {e(m['link'])}" if m["link"] else "🔗 Ссылка появится позже",
             "", f"✋ Идут ({len(going)}): " + (", ".join(e(g) for g in going[:30]) if going else "пока никто"),
             f"\n<i>Мит №{mid}</i>"]
    return "\n".join(lines)


def meet_kb(mid: int):
    m, _ = get_meet(mid)
    if m["cancelled"]:
        return None
    rows = [[InlineKeyboardButton("✋ Иду", callback_data=f"go:{mid}"),
             InlineKeyboardButton("🙅 Не иду", callback_data=f"no:{mid}")]]
    if m["link"]:
        rows.append([InlineKeyboardButton("🎥 Войти в звонок", url=m["link"])])
    return InlineKeyboardMarkup(rows)


async def refresh_card(ctx, mid: int):
    m, _ = get_meet(mid)
    if not m["msg_id"]:
        return
    try:
        await ctx.bot.edit_message_text(meet_card(mid), chat_id=m["chat_id"], message_id=m["msg_id"],
                                        parse_mode=ParseMode.HTML, reply_markup=meet_kb(mid),
                                        disable_web_page_preview=True)
    except BadRequest:
        pass


def upcoming_meets(user_id=None):
    now = int(datetime.now(TZ).timestamp()) - 3600
    with db() as c:
        if user_id:
            return c.execute("""SELECT m.* FROM meets m JOIN rsvp r ON r.meet_id=m.id
                                WHERE r.user_id=? AND m.start_ts>? AND m.cancelled=0 ORDER BY m.start_ts""",
                             (user_id, now)).fetchall()
        return c.execute("SELECT * FROM meets WHERE start_ts>? AND cancelled=0 ORDER BY start_ts LIMIT 10",
                         (now,)).fetchall()


async def send_meet_list(msg, rows, empty):
    if not rows:
        await msg.reply_text(empty)
        return
    for m in rows:
        await msg.reply_text(meet_card(m["id"]), parse_mode=ParseMode.HTML,
                             reply_markup=meet_kb(m["id"]), disable_web_page_preview=True)


async def meets_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await send_meet_list(update.effective_message, upcoming_meets(), "Ближайших митов нет. Создайте: /meet")


async def my_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await send_meet_list(update.effective_message, upcoming_meets(update.effective_user.id),
                         "Вы пока не отметились ни на одном мите. Посмотреть все: /meets")


async def link_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/link 5 https://meet.google.com/xxx — добавить или сменить ссылку (только ведущий)."""
    if len(ctx.args) != 2 or not ctx.args[0].isdigit() or not re.match(r"^https://\S+$", ctx.args[1]):
        await update.message.reply_text("Формат: /link <номер мита> <https://ссылка>")
        return
    mid = int(ctx.args[0])
    m, _ = get_meet(mid)
    if not m or m["host_id"] != update.effective_user.id:
        await update.message.reply_text("Менять ссылку может только ведущий мита.")
        return
    with db() as c:
        c.execute("UPDATE meets SET link=? WHERE id=?", (ctx.args[1], mid))
    await refresh_card(ctx, mid)
    await update.message.reply_text("Ссылка обновлена ✅")


async def cancelmeet_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if len(ctx.args) != 1 or not ctx.args[0].isdigit():
        await update.message.reply_text("Формат: /cancelmeet <номер мита>")
        return
    mid = int(ctx.args[0])
    m, _ = get_meet(mid)
    if not m or m["host_id"] != update.effective_user.id:
        await update.message.reply_text("Отменить мит может только ведущий.")
        return
    with db() as c:
        c.execute("UPDATE meets SET cancelled=1 WHERE id=?", (mid,))
        users = [r["user_id"] for r in c.execute("SELECT user_id FROM rsvp WHERE meet_id=?", (mid,))]
    await refresh_card(ctx, mid)
    for uid in users:
        if uid != m["host_id"]:
            await safe_send(ctx.bot, uid, f"❌ Мит «{e(m['title'])}» отменён ведущим.")
    await update.message.reply_text("Мит отменён, участники предупреждены.")


async def safe_send(bot, chat_id, text, **kw):
    try:
        await bot.send_message(chat_id, text, parse_mode=ParseMode.HTML, disable_web_page_preview=True, **kw)
        return True
    except (Forbidden, BadRequest):
        return False


# ---------------------------------------------------------------- инлайн-кнопки
async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data, u = q.data, q.from_user
    remember_user(u)

    if data.startswith(("go:", "no:")):
        mid = int(data[3:])
        m, _ = get_meet(mid)
        if not m or m["cancelled"]:
            await q.answer("Мит отменён или не найден")
            return
        with db() as c:
            if data.startswith("go:"):
                c.execute("INSERT OR IGNORE INTO rsvp VALUES(?,?,?)", (mid, u.id, u.full_name))
            else:
                c.execute("DELETE FROM rsvp WHERE meet_id=? AND user_id=?", (mid, u.id))
        if data.startswith("go:"):
            ok = await safe_send(ctx.bot, u.id, f"✅ Вы идёте на «{e(m['title'])}». Напомню за 30 минут.")
            await q.answer("Отметили!" if ok else "Отметили! Напишите боту /start в личке, чтобы получать напоминания.",
                           show_alert=not ok)
        else:
            await q.answer("Убрали вас из списка")
        try:
            await q.edit_message_text(meet_card(mid), parse_mode=ParseMode.HTML, reply_markup=meet_kb(mid),
                                      disable_web_page_preview=True)
        except BadRequest:
            pass
        if q.message and (q.message.chat_id, q.message.message_id) != (m["chat_id"], m["msg_id"]):
            await refresh_card(ctx, mid)
        return

    await q.answer()
    if data.startswith("t:"):
        await send_card(q.message, data[2:], u.id)
    elif data.startswith("m:"):
        _, no, evid = data.split(":")
        ev = next(x for x in EVENTS if x["id"] == evid)
        text = f"⚔️ {team(no)} · <b>{e(ev['n'])}</b>\n" + "\n".join(match_lines(no, ev))
        await q.message.reply_text(text[:4000], parse_mode=ParseMode.HTML)
    elif data.startswith("c:"):
        country = data[2:]
        rows = teams_in(country)
        page = rows[:40]
        kb = [[InlineKeyboardButton(f"#{r['number']} {r['name']}" + (f" · {r['city']}" if r["city"] else ""),
                                    callback_data=f"t:{r['number']}")] for r in page]
        more = f"\nПоказаны первые 40 из {len(rows)} — для остальных используйте поиск по названию." if len(rows) > 40 else ""
        await q.message.reply_text(f"🌍 <b>{e(country)}</b> — {len(rows)} команд. Сначала те, у кого есть контакты.{more}",
                                   parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(kb))


# ---------------------------------------------------------------- напоминания о митах
async def reminder_loop(app: Application):
    while True:
        try:
            now = int(datetime.now(TZ).timestamp())
            with db() as c:
                soon = c.execute("SELECT * FROM meets WHERE cancelled=0 AND reminded=0 AND start_ts-?<=? AND start_ts>?",
                                 (now, int(REMIND_BEFORE.total_seconds()), now)).fetchall()
                live = c.execute("SELECT * FROM meets WHERE cancelled=0 AND started=0 AND start_ts<=? AND start_ts>?",
                                 (now, now - 600)).fetchall()
            for m, kind in [(m, "soon") for m in soon] + [(m, "live") for m in live]:
                with db() as c:
                    users = [r["user_id"] for r in c.execute("SELECT user_id FROM rsvp WHERE meet_id=?", (m["id"],))]
                    c.execute(f"UPDATE meets SET {'reminded' if kind == 'soon' else 'started'}=1 WHERE id=?", (m["id"],))
                mins = max(1, (m["start_ts"] - now) // 60)
                text = (f"⏰ Через {mins} мин начинается мит «{e(m['title'])}»" if kind == "soon"
                        else f"🔴 Мит «{e(m['title'])}» начинается сейчас!")
                kb = InlineKeyboardMarkup([[InlineKeyboardButton("🎥 Войти в звонок", url=m["link"])]]) if m["link"] else None
                for uid in users:
                    await safe_send(app.bot, uid, text, reply_markup=kb)
                if m["chat_id"] not in users:
                    await safe_send(app.bot, m["chat_id"], text, reply_markup=kb)
        except Exception:
            log.exception("reminder loop")
        await asyncio.sleep(60)


async def post_init(app: Application):
    await app.bot.set_my_commands([
        ("start", "Главное меню"), ("team", "Найти команду: /team 33423"), ("add", "Добавить или изменить свою команду"),
        ("quota", "Квоты на Central Asia"), ("meet", "Создать мит"), ("meets", "Ближайшие миты"),
        ("my", "Мои миты"), ("cancel", "Отмена"),
    ])
    asyncio.get_running_loop().create_task(reminder_loop(app))


async def team_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = " ".join(ctx.args).strip()
    if not q:
        await update.message.reply_text("Формат: /team 33423 или /team QUANT")
    elif q.lstrip("#").isdigit():
        await send_card(update.message, q.lstrip("#"), update.effective_user.id)
    else:
        await name_results(update.message, q, update.effective_user.id)


async def quota_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(quota_text(), parse_mode=ParseMode.HTML)


def main():
    if not TOKEN:
        raise SystemExit("Укажите токен: BOT_TOKEN=... python bot.py")
    init_db()
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    text = filters.TEXT & ~filters.COMMAND
    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("meet", meet_start), MessageHandler(filters.Regex(f"^{re.escape(B_NEWMEET)}$"), meet_start)],
        states={TITLE: [MessageHandler(text, meet_title)], WHEN: [MessageHandler(text, meet_when)],
                LINK: [MessageHandler(text, meet_link)]},
        fallbacks=[CommandHandler("cancel", cancel)], conversation_timeout=600))
    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("add", add_start), MessageHandler(filters.Regex(f"^{re.escape(B_ADD)}$"), add_start),
                      CallbackQueryHandler(edit_start, pattern=r"^edit:")],
        states={A_NUM: [MessageHandler(text, add_num)], A_NAME: [MessageHandler(text, add_name)],
                A_CITY: [MessageHandler(text, add_city)], A_COUNTRY: [MessageHandler(text, add_country)],
                A_IG: [MessageHandler(text, add_ig)], A_TG: [MessageHandler(text, add_tg)],
                A_CONTACT: [MessageHandler(text, add_contact)], A_ABOUT: [MessageHandler(text, add_about)]},
        fallbacks=[CommandHandler("cancel", cancel)], conversation_timeout=900, per_message=False))
    app.add_handler(CommandHandler(["start", "help"], start))
    app.add_handler(CommandHandler("team", team_cmd))
    app.add_handler(CommandHandler("quota", quota_cmd))
    app.add_handler(CommandHandler("meets", meets_cmd))
    app.add_handler(CommandHandler("my", my_cmd))
    app.add_handler(CommandHandler("link", link_cmd))
    app.add_handler(CommandHandler("cancelmeet", cancelmeet_cmd))
    app.add_handler(CommandHandler("delteam", delteam_cmd))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(text, on_text))
    log.info("Altyn TeamLink запущен")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
