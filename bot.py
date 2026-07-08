"""
Osobný Telegram reminder bot pre Denisa.
Beží 24/7, komunikuje po slovensky, dáta ukladá do SQLite.

Knižnice: python-telegram-bot[job-queue] (JobQueue je postavený na APScheduler),
python-dotenv. Časová zóna: Europe/Bratislava.
"""

import logging
import os
import re
import sqlite3
from datetime import datetime, timedelta, time, date
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# --------------------------------------------------------------------------- #
#  Konfigurácia
# --------------------------------------------------------------------------- #
load_dotenv()

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")
DB_PATH = os.getenv("DB_PATH", "reminder.db")
TZ = ZoneInfo("Europe/Bratislava")

# Kedy bot pripomína cvičenie brucha (5x denne)
ABS_HOURS = [7, 10, 13, 16, 19]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger("reminder-bot")

SK_WEEKDAYS = {
    "pondelok": 0, "utorok": 1, "streda": 2, "stredu": 2,
    "stvrtok": 3, "štvrtok": 3, "piatok": 4,
    "sobota": 5, "sobotu": 5, "nedela": 6, "nedeľa": 6, "nedelu": 6, "nedeľu": 6,
}
WEEKDAY_NAMES = ["pondelok", "utorok", "streda", "štvrtok", "piatok", "sobota", "nedeľa"]


# --------------------------------------------------------------------------- #
#  Databáza
# --------------------------------------------------------------------------- #
def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                text         TEXT    NOT NULL,
                type         TEXT    NOT NULL DEFAULT 'once',  -- once|daily|weekly|goal
                due_date     TEXT,                            -- YYYY-MM-DD (once)
                due_time     TEXT,                            -- HH:MM
                weekday      INTEGER,                         -- 0=Po .. 6=Ne (weekly)
                done         INTEGER NOT NULL DEFAULT 0,       -- once/goal
                done_date    TEXT,                            -- posledný deň splnenia (recurring)
                notified_60  INTEGER NOT NULL DEFAULT 0,
                notified_30  INTEGER NOT NULL DEFAULT 0,
                created_at   TEXT    NOT NULL
            );

            CREATE TABLE IF NOT EXISTS state (
                key   TEXT PRIMARY KEY,
                value TEXT
            );
            """
        )
    logger.info("Databáza pripravená (%s)", DB_PATH)


def set_state(key: str, value: str):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO state(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


def get_state(key: str, default=None):
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


# --------------------------------------------------------------------------- #
#  Pomocníci pre čas
# --------------------------------------------------------------------------- #
def now_local() -> datetime:
    return datetime.now(TZ)


def today_iso() -> str:
    return now_local().date().isoformat()


def tomorrow_iso() -> str:
    return (now_local().date() + timedelta(days=1)).isoformat()


# --------------------------------------------------------------------------- #
#  Parsovanie textu úlohy
# --------------------------------------------------------------------------- #
TIME_RE = re.compile(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\b")
DATE_RE = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})?\b")
INTERVAL_RE = re.compile(r"každ[ée]?\w*\s*(\d{1,2})\s*hod\w*", re.IGNORECASE)

# Okno, v ktorom sa rozposielajú intervalové pripomienky ("každé N hodiny")
INTERVAL_DAY_START = 8
INTERVAL_DAY_END = 22


def parse_time(text: str):
    """Nájde prvý čas HH:MM. Vráti (HH:MM, text_bez_casu) alebo (None, text)."""
    m = TIME_RE.search(text)
    if not m:
        return None, text
    hh, mm = int(m.group(1)), int(m.group(2))
    cleaned = (text[: m.start()] + text[m.end():]).strip()
    return f"{hh:02d}:{mm:02d}", cleaned


def parse_all_times(text: str):
    """Nájde VŠETKY časy HH:MM v texte. Vráti (zoznam_casov, text_bez_casov)."""
    times = [f"{int(h):02d}:{int(m):02d}" for h, m in TIME_RE.findall(text)]
    cleaned = TIME_RE.sub("", text).strip()
    return times, cleaned


def parse_interval(text: str, start_hour: int = None):
    """
    Nájde vzor 'každé N hodiny/hodín'. Vráti (zoznam_casov alebo None, text_bez_vzoru).
    Časy sa generujú od `start_hour` (alebo od aktuálnej hodiny) do INTERVAL_DAY_END,
    v kroku N hodín.
    """
    m = INTERVAL_RE.search(text)
    if not m:
        return None, text
    n = int(m.group(1))
    cleaned = (text[: m.start()] + text[m.end():]).strip()

    if start_hour is None:
        now = now_local()
        start_hour = now.hour + (1 if now.minute > 0 else 0)
    start_hour = max(start_hour, INTERVAL_DAY_START)

    times = []
    h = start_hour
    while h <= INTERVAL_DAY_END:
        times.append(f"{h:02d}:00")
        h += n
    if not times:
        times = [f"{INTERVAL_DAY_END:02d}:00"]
    return times, cleaned


def parse_date(text: str):
    """
    Nájde dátum. Podporuje: dnes, zajtra, pozajtra, DD.MM. alebo DD.MM.YYYY.
    Vráti (YYYY-MM-DD alebo None, text_bez_datumu).
    """
    low = text.lower()
    today = now_local().date()

    for kw, delta in (("pozajtra", 2), ("zajtra", 1), ("dnes", 0)):
        if kw in low:
            d = today + timedelta(days=delta)
            # odstráň kľúčové slovo (case-insensitive)
            text = re.sub(kw, "", text, flags=re.IGNORECASE).strip()
            return d.isoformat(), text

    m = DATE_RE.search(text)
    if m:
        dd, mm = int(m.group(1)), int(m.group(2))
        yyyy = int(m.group(3)) if m.group(3) else today.year
        try:
            d = date(yyyy, mm, dd)
            # ak dátum už bol tento rok a rok nebol zadaný, posuň na budúci rok
            if not m.group(3) and d < today:
                d = date(yyyy + 1, mm, dd)
            cleaned = (text[: m.start()] + text[m.end():]).strip()
            return d.isoformat(), cleaned
        except ValueError:
            pass
    return None, text


def parse_weekday(text: str):
    """Nájde deň v týždni. Vráti (weekday_int alebo None, text_bez_dna)."""
    low = text.lower()
    for word, idx in SK_WEEKDAYS.items():
        if re.search(rf"\b{word}\b", low):
            text = re.sub(rf"\b{word}\b", "", text, flags=re.IGNORECASE).strip()
            return idx, text
    return None, text


def clean_text(text: str) -> str:
    """Odstráni prebytočné spojky/medzery z rozparsovaného textu."""
    text = re.sub(r"\s+", " ", text).strip()
    # odstráň osamotené spojky ("o", "na", "v"...), ktoré zvýšia po vytiahnutí dní/časov
    text = re.sub(r"\b(o|na|vo|do)\b\s*", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"^(v|každ\w*|kazd\w*)\s+", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"\s+", " ", text).strip()
    return text


# --------------------------------------------------------------------------- #
#  Vytváranie / dotazy úloh
# --------------------------------------------------------------------------- #
def add_once_or_goal(raw: str) -> list:
    """
    Pridá jednorazovú úlohu (s dátumom/časom) alebo dlhodobý cieľ (bez termínu).
    Podporuje viacero časov naraz (explicitne vypísaných, alebo cez 'každé N hodiny') -
    v tom prípade vytvorí jednu úlohu na každý čas. Vráti zoznam vytvorených riadkov.
    """
    due_date, rest = parse_date(raw)

    # najprv skús "každé N hodiny" (interval), inak vezmi všetky explicitné časy
    is_today = due_date is None or due_date == today_iso()
    interval_times, rest_after_interval = parse_interval(
        rest, start_hour=None if is_today else INTERVAL_DAY_START
    )
    if interval_times:
        times, rest = interval_times, rest_after_interval
    else:
        times, rest = parse_all_times(rest)

    text = clean_text(rest) or raw.strip()

    ttype = "once" if (due_date or times) else "goal"
    if times and not due_date:
        due_date = today_iso()

    times_list = times or [None]
    rows = []
    with get_conn() as conn:
        for t in times_list:
            cur = conn.execute(
                "INSERT INTO tasks(text, type, due_date, due_time, created_at) "
                "VALUES(?,?,?,?,?)",
                (text, ttype, due_date, t, now_local().isoformat()),
            )
            task_id = cur.lastrowid
            rows.append(conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
    return rows


def parse_weekly_multi(raw: str):
    """
    Nájde jeden alebo viac dní v týždni, každý voliteľne so svojím vlastným časom
    (napr. 'utorok 8:00 štvrtok 10:00 nedeľu 12:00'). Čas sa vždy páruje s NAJBLIŽŠÍM
    predchádzajúcim dňom. Ak je za jedným dňom viac časov (napr. 'štvrtok 9:00 15:00'),
    vytvorí pre ten deň viac záznamov (jeden na každý čas).

    Vráti (zoznam {"weekday":int, "time":str|None}, text_bez_dni_a_casov) alebo
    (None, raw) ak sa nenašiel žiadny deň.
    """
    matches = []
    low = raw.lower()
    for word, idx in SK_WEEKDAYS.items():
        for m in re.finditer(rf"\b{word}\b", low):
            matches.append((m.start(), m.end(), "day", idx))
    for m in TIME_RE.finditer(raw):
        matches.append((m.start(), m.end(), "time", f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"))

    if not any(k == "day" for _, _, k, _ in matches):
        return None, raw

    matches.sort(key=lambda x: x[0])

    entries = []
    current = None       # posledný pridaný záznam, ak ešte čaká na čas
    last_weekday = None   # posledný videný deň (pre replikáciu pri viac časoch za sebou)
    default_time = None   # čas nájdený skôr, než akýkoľvek deň

    for _, _, kind, value in matches:
        if kind == "day":
            entry = {"weekday": value, "time": None}
            entries.append(entry)
            current = entry
            last_weekday = value
        else:
            if current is not None and current["time"] is None:
                current["time"] = value
                current = None
            elif last_weekday is not None:
                entries.append({"weekday": last_weekday, "time": value})
            else:
                default_time = value

    for e in entries:
        if e["time"] is None:
            e["time"] = default_time

    spans = sorted((s, e) for s, e, _, _ in matches)
    pieces, last = [], 0
    for s, e in spans:
        pieces.append(raw[last:s])
        last = e
    pieces.append(raw[last:])
    cleaned = "".join(pieces)

    return entries, cleaned


def add_recurring(raw: str) -> list:
    """
    Pridá opakujúcu sa pripomienku.
    - Ak text obsahuje deň/dni v týždni (aj viac naraz, každý pokojne s vlastným časom) -> weekly.
    - Inak 'denne'/'každý deň' (aj viackrát denne / 'každé N hodiny') -> daily.
    Vráti zoznam vytvorených riadkov.
    """
    weekly_entries, rest = parse_weekly_multi(raw)

    if weekly_entries:
        text = clean_text(rest) or raw.strip()
        rows = []
        with get_conn() as conn:
            for e in weekly_entries:
                cur = conn.execute(
                    "INSERT INTO tasks(text, type, due_time, weekday, created_at) "
                    "VALUES(?,?,?,?,?)",
                    (text, "weekly", e["time"], e["weekday"], now_local().isoformat()),
                )
                task_id = cur.lastrowid
                rows.append(conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
        return rows

    # bez dňa v týždni -> denná pripomienka (podporuje aj 'každé N hodiny' a viac časov)
    interval_times, rest = parse_interval(raw, start_hour=INTERVAL_DAY_START)
    if interval_times:
        due_times = interval_times
    else:
        due_times, rest = parse_all_times(rest)

    rest = re.sub(r"každý deň|kazdy den|denne|denně", "", rest, flags=re.IGNORECASE).strip()
    text = clean_text(rest) or raw.strip()
    times = due_times or [None]

    rows = []
    with get_conn() as conn:
        for t in times:
            cur = conn.execute(
                "INSERT INTO tasks(text, type, due_time, weekday, created_at) "
                "VALUES(?,?,?,?,?)",
                (text, "daily", t, None, now_local().isoformat()),
            )
            task_id = cur.lastrowid
            rows.append(conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
    return rows


def is_recurring_done_today(row) -> bool:
    return row["done_date"] == today_iso()


def tasks_for_date(target_iso: str):
    """Vráti úlohy relevantné pre daný deň (jednorazové + denné + týždenné)."""
    wd = date.fromisoformat(target_iso).weekday()
    with get_conn() as conn:
        once = conn.execute(
            "SELECT * FROM tasks WHERE type='once' AND due_date=? "
            "ORDER BY COALESCE(due_time,'99:99')",
            (target_iso,),
        ).fetchall()
        daily = conn.execute(
            "SELECT * FROM tasks WHERE type='daily' ORDER BY COALESCE(due_time,'99:99')"
        ).fetchall()
        weekly = conn.execute(
            "SELECT * FROM tasks WHERE type='weekly' AND weekday=? "
            "ORDER BY COALESCE(due_time,'99:99')",
            (wd,),
        ).fetchall()
    return list(once) + list(daily) + list(weekly)


def active_tasks():
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM tasks WHERE "
            "(type IN ('once','goal') AND done=0) OR type IN ('daily','weekly') "
            "ORDER BY type, COALESCE(due_date,''), COALESCE(due_time,'99:99')"
        ).fetchall()


# --------------------------------------------------------------------------- #
#  Formátovanie
# --------------------------------------------------------------------------- #
def fmt_task(row, for_iso: str = None) -> str:
    mark = "✅" if _is_done(row, for_iso) else "⬜"
    parts = [f"{mark} #{row['id']} {row['text']}"]
    if row["type"] == "once":
        extra = []
        if row["due_date"]:
            extra.append(row["due_date"])
        if row["due_time"]:
            extra.append(f"o {row['due_time']}")
        if extra:
            parts.append(f"({' '.join(extra)})")
    elif row["type"] == "daily":
        parts.append("(každý deň" + (f" o {row['due_time']}" if row["due_time"] else "") + ")")
    elif row["type"] == "weekly":
        wd = WEEKDAY_NAMES[row["weekday"]] if row["weekday"] is not None else "?"
        parts.append(f"(každý {wd}" + (f" o {row['due_time']}" if row["due_time"] else "") + ")")
    elif row["type"] == "goal":
        parts.append("(cieľ)")
    return " ".join(parts)


def _is_done(row, for_iso=None) -> bool:
    if row["type"] in ("once", "goal"):
        return bool(row["done"])
    return row["done_date"] == (for_iso or today_iso())


def render_list(rows, for_iso=None, empty="Nič tu nemáš. 🎉") -> str:
    if not rows:
        return empty
    return "\n".join(fmt_task(r, for_iso) for r in rows)


# --------------------------------------------------------------------------- #
#  Príkazy
# --------------------------------------------------------------------------- #
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    await update.message.reply_text(
        "Ahoj Denis! 👋 Som tvoj osobný reminder bot.\n\n"
        f"Tvoje Chat ID je: {chat_id}\n"
        "(vlož ho do .env ako CHAT_ID, aby ti bot mohol písať sám od seba)\n\n"
        "Napíš /help pre zoznam príkazov."
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📋 Príkazy:\n"
        "/pridaj [text] – nová úloha (napr. /pridaj zajtra 13:30 doktor)\n"
        "/pravidelne [text] – opakujúca sa pripomienka\n"
        "   • /pravidelne každý deň 20 opakovaní brucho\n"
        "   • /pravidelne štvrtok testosterón pichnutie\n"
        "/dnes – dnešné úlohy\n"
        "/zajtra – zajtrajšie úlohy\n"
        "/zoznam – všetky aktívne úlohy\n"
        "/splnil [číslo] – označí úlohu ako splnenú (/splnil brucho pre cvičenie)\n"
        "/vymaz [číslo] – vymaže úlohu\n\n"
        "Večer o 21:00 sa ťa spýtam na zajtrajšie úlohy – stačí mi ich napísať."
    )


async def cmd_pridaj(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw = " ".join(context.args).strip()
    if not raw:
        await update.message.reply_text("Napíš čo pridať, napr.: /pridaj zajtra 13:30 doktor")
        return
    rows = add_once_or_goal(raw)
    label = "Pridané úlohy:" if len(rows) > 1 else "Pridané:"
    await update.message.reply_text(label + "\n" + "\n".join(fmt_task(r) for r in rows))


async def cmd_pravidelne(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw = " ".join(context.args).strip()
    if not raw:
        await update.message.reply_text(
            "Napíš pripomienku, napr.:\n"
            "/pravidelne každý deň 20 opakovaní brucho\n"
            "/pravidelne štvrtok testosterón pichnutie"
        )
        return
    rows = add_recurring(raw)
    label = "Pridané pravidelné pripomienky:" if len(rows) > 1 else "Pridaná pravidelná pripomienka:"
    await update.message.reply_text(label + "\n" + "\n".join(fmt_task(r) for r in rows))


async def cmd_dnes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = tasks_for_date(today_iso())
    await update.message.reply_text("📅 Dnes:\n" + render_list(rows, today_iso()))


async def cmd_zajtra(update: Update, context: ContextTypes.DEFAULT_TYPE):
    t = tomorrow_iso()
    rows = tasks_for_date(t)
    await update.message.reply_text("📅 Zajtra:\n" + render_list(rows, t))


async def cmd_zoznam(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = active_tasks()
    await update.message.reply_text("🗂 Všetky aktívne úlohy:\n" + render_list(rows))


async def cmd_splnil(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Napíš číslo úlohy, napr.: /splnil 3")
        return

    key = context.args[0].lower()
    if key in ("brucho", "cvicenie", "cvičenie", "abs"):
        set_state("abs_done_date", today_iso())
        await update.message.reply_text("💪 Super, brucho máš dnes hotové!")
        return

    try:
        task_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("Číslo úlohy musí byť číslo. Napr.: /splnil 3")
        return

    with get_conn() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            await update.message.reply_text(f"Úlohu #{task_id} som nenašiel.")
            return
        if row["type"] in ("once", "goal"):
            conn.execute("UPDATE tasks SET done=1 WHERE id=?", (task_id,))
        else:
            conn.execute("UPDATE tasks SET done_date=? WHERE id=?", (today_iso(), task_id))
    await update.message.reply_text(f"✅ Hotovo: {row['text']}")


async def cmd_vymaz(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Napíš číslo úlohy, napr.: /vymaz 3")
        return
    try:
        task_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("Číslo úlohy musí byť číslo. Napr.: /vymaz 3")
        return
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            await update.message.reply_text(f"Úlohu #{task_id} som nenašiel.")
            return
        conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
    await update.message.reply_text(f"🗑 Vymazané: {row['text']}")


# --------------------------------------------------------------------------- #
#  Voľný text (zajtrajšie úlohy + "splnil")
# --------------------------------------------------------------------------- #
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip()
    low = text.lower()

    # rýchle označenie cvičenia
    if low in ("splnil", "splnené", "splnene", "hotovo", "brucho hotovo"):
        set_state("abs_done_date", today_iso())
        await update.message.reply_text("💪 Zapísané, brucho dnes hotové!")
        return

    # čakáme na zajtrajšie úlohy (po večernej otázke o 21:00)
    awaiting = get_state("awaiting_tomorrow")
    if awaiting == tomorrow_iso():
        added = []
        for line in text.splitlines():
            line = line.strip(" -•\t")
            if not line:
                continue
            due_time, rest = parse_time(line)
            item = clean_text(rest) or line
            with get_conn() as conn:
                conn.execute(
                    "INSERT INTO tasks(text, type, due_date, due_time, created_at) "
                    "VALUES(?,?,?,?,?)",
                    (item, "once", tomorrow_iso(), due_time, now_local().isoformat()),
                )
            added.append(f"• {item}" + (f" o {due_time}" if due_time else ""))
        set_state("awaiting_tomorrow", "")
        await update.message.reply_text(
            "Super, na zajtra som si zapísal:\n" + "\n".join(added) +
            "\n\nRáno o 7:00 ti ich pripomeniem. 😴"
        )
        return

    await update.message.reply_text(
        "Nerozumiem 🤔. Skús /help alebo /pridaj [text]."
    )


# --------------------------------------------------------------------------- #
#  Naplánované správy (JobQueue / APScheduler)
# --------------------------------------------------------------------------- #
async def send(context: ContextTypes.DEFAULT_TYPE, text: str):
    if not CHAT_ID:
        logger.warning("CHAT_ID nie je nastavené – nemôžem poslať proaktívnu správu.")
        return
    await context.bot.send_message(chat_id=int(CHAT_ID), text=text)


def _pending_today():
    rows = tasks_for_date(today_iso())
    return [r for r in rows if not _is_done(r, today_iso())]


async def job_morning(context: ContextTypes.DEFAULT_TYPE):
    set_state("awaiting_tomorrow", "")  # zruš čakanie z včera
    rows = tasks_for_date(today_iso())
    events = [r for r in rows if r["type"] == "once" and r["due_time"]]

    msg = ["☀️ Dobré ráno, Denis! Tu je dnešný plán:\n"]
    msg.append(render_list(rows, today_iso(), empty="Dnes nemáš naplánované žiadne úlohy."))
    if events:
        msg.append("\n⏰ Špeciálne udalosti dnes:")
        for e in events:
            msg.append(f"• {e['due_time']} – {e['text']}")
    msg.append("\n💪 Nezabudni: urob 20 opakovaní na brucho a napi sa zeleného čaju!")
    await send(context, "\n".join(msg))


async def job_noon(context: ContextTypes.DEFAULT_TYPE):
    pending = _pending_today()
    if pending:
        msg = "🕛 Obedňajší check-in. Ešte ťa dnes čaká:\n" + render_list(pending, today_iso())
    else:
        msg = "🕛 Obedňajší check-in: zatiaľ máš všetko splnené. Len tak ďalej! 👏"
    await send(context, msg)


async def job_afternoon(context: ContextTypes.DEFAULT_TYPE):
    pending = _pending_today()
    body = render_list(pending, today_iso(), empty="Všetko splnené, super!")
    await send(
        context,
        "🕔 Poobedný check:\n" + body + "\n\n💪 A čo takto ďalšia séria na brucho?",
    )


async def job_evening(context: ContextTypes.DEFAULT_TYPE):
    set_state("awaiting_tomorrow", tomorrow_iso())
    await send(
        context,
        "🌙 Denis, čo máš zajtra?\n"
        "Napíš mi úlohy (každú na nový riadok, môžeš pridať aj čas) "
        "a ja ti ich ráno pripomeniem.\n\n"
        "Napr.:\n13:30 doktor\nzavolať mame\nnákup",
    )


async def job_abs(context: ContextTypes.DEFAULT_TYPE):
    if get_state("abs_done_date") == today_iso():
        return  # dnes už splnené
    await send(
        context,
        "💪 Pripomienka: cvičenie na brucho (20 opakovaní).\n"
        "Keď to máš, napíš /splnil brucho (alebo len 'splnil').",
    )


async def job_check_appointments(context: ContextTypes.DEFAULT_TYPE):
    """Beží každú minútu – posiela upozornenie 60 a 30 minút pred termínom."""
    now = now_local()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE type='once' AND done=0 "
            "AND due_date=? AND due_time IS NOT NULL",
            (today_iso(),),
        ).fetchall()

    for r in rows:
        try:
            hh, mm = map(int, r["due_time"].split(":"))
        except (ValueError, AttributeError):
            continue
        target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        minutes_left = (target - now).total_seconds() / 60

        if not r["notified_60"] and 58 <= minutes_left <= 62:
            await send(context, f"⏰ O 60 minút: {r['text']} (o {r['due_time']})")
            with get_conn() as conn:
                conn.execute("UPDATE tasks SET notified_60=1 WHERE id=?", (r["id"],))
        elif not r["notified_30"] and 28 <= minutes_left <= 32:
            await send(context, f"⏰ O 30 minút: {r['text']} (o {r['due_time']})")
            with get_conn() as conn:
                conn.execute("UPDATE tasks SET notified_30=1 WHERE id=?", (r["id"],))


# --------------------------------------------------------------------------- #
#  Štart
# --------------------------------------------------------------------------- #
def main():
    if not TOKEN:
        raise SystemExit("Chýba TELEGRAM_BOT_TOKEN v .env")

    # Na Windows (a pri antivíruse skenujúcom HTTPS) použi certifikáty z OS,
    # inak zlyhá SSL overenie voči Telegramu.
    try:
        import truststore
        truststore.inject_into_ssl()
        logger.info("truststore aktívny – používam systémové certifikáty.")
    except Exception as e:  # pragma: no cover
        logger.warning("truststore sa nenačítal (%s) – pokračujem s certifi.", e)

    init_db()

    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("pridaj", cmd_pridaj))
    app.add_handler(CommandHandler("pravidelne", cmd_pravidelne))
    app.add_handler(CommandHandler("dnes", cmd_dnes))
    app.add_handler(CommandHandler("zajtra", cmd_zajtra))
    app.add_handler(CommandHandler("zoznam", cmd_zoznam))
    app.add_handler(CommandHandler("splnil", cmd_splnil))
    app.add_handler(CommandHandler("vymaz", cmd_vymaz))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    jq = app.job_queue
    jq.run_daily(job_morning, time(7, 0, tzinfo=TZ), name="morning")
    jq.run_daily(job_noon, time(12, 0, tzinfo=TZ), name="noon")
    jq.run_daily(job_afternoon, time(17, 0, tzinfo=TZ), name="afternoon")
    jq.run_daily(job_evening, time(21, 0, tzinfo=TZ), name="evening")
    for h in ABS_HOURS:
        jq.run_daily(job_abs, time(h, 0, tzinfo=TZ), name=f"abs_{h}")
    jq.run_repeating(job_check_appointments, interval=60, first=10, name="appointments")

    logger.info("Bot beží. Čakám na správy...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
