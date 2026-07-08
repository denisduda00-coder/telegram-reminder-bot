# 🤖 Osobný Telegram reminder bot

Bot beží 24/7, píše po slovensky, sám od seba pripomína úlohy a cvičenie,
a večer sa pýta na zajtrajšie úlohy. Dáta drží v SQLite.

## Čo bot vie

**Sám od seba píše:**
- **07:00** – ranné zhrnutie dnešných úloh + udalostí + „urob 20 opakovaní na brucho“
- **12:00** – obedňajší check-in (čo je ešte nesplnené)
- **17:00** – poobedný check + pripomienka cvičenia
- **21:00** – „Denis, čo máš zajtra?“ (napíšeš úlohy, ráno ti ich pošle)
- **Cvičenie brucha 5×/deň** (07, 10, 13, 16, 19) – kým nenapíšeš `splnil`
- **Jednorazové termíny** – upozornenie **60 min** a **30 min** pred časom
  (napr. udalosť o 10:00 → správa o 09:00 aj 09:30)

**Príkazy:**
| Príkaz | Čo robí |
|--------|---------|
| `/pridaj zajtra 13:30 doktor` | pridá jednorazovú úlohu |
| `/pravidelne každý deň 20 opakovaní brucho` | denná pripomienka |
| `/pravidelne štvrtok testosterón pichnutie` | týždenná pripomienka |
| `/pridaj naučiť sa po anglicky` | dlhodobý cieľ (bez termínu) |
| `/dnes` | dnešné úlohy |
| `/zajtra` | zajtrajšie úlohy |
| `/zoznam` | všetky aktívne úlohy |
| `/splnil 3` | označí úlohu #3 ako splnenú |
| `/splnil brucho` | označí dnešné cvičenie za hotové |
| `/vymaz 3` | vymaže úlohu #3 |

---

## 1️⃣ Ako získať Telegram Bot Token (BotFather)

1. V Telegrame nájdi **@BotFather** (má modrú fajku).
2. Napíš `/newbot`.
3. Zadaj **meno** bota (napr. `Denis Reminder`).
4. Zadaj **username** – musí končiť na `bot` (napr. `denis_reminder_bot`).
5. BotFather ti pošle **token** v tvare `123456789:AAExxxx...`.
6. Tento token vlož do `.env` ako `TELEGRAM_BOT_TOKEN`.

> Token nikomu neposielaj – je to heslo k tvojmu botovi.

---

## 2️⃣ Ako zistiť svoj Chat ID

1. Otvor svojho nového bota v Telegrame (klikni na jeho odkaz od BotFathera).
2. Napíš mu `/start`.
3. Bot ti odpovie a **rovno ti napíše tvoje Chat ID**.
4. Toto číslo vlož do `.env` ako `CHAT_ID`.

> Bez `CHAT_ID` bot vie odpovedať na príkazy, ale nevie ti písať sám od seba.
> (Alternatíva: napíš botovi hocičo a otvor
> `https://api.telegram.org/bot<TVOJ_TOKEN>/getUpdates` – v odpovedi nájdeš `"chat":{"id":...}`.)

---

## 3️⃣ Lokálne spustenie (test pred nasadením)

Potrebuješ **Python 3.10+**.

```bash
# 1. prejdi do priečinka
cd telegram-reminder-bot

# 2. (odporúčané) virtuálne prostredie
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

# 3. nainštaluj knižnice
pip install -r requirements.txt

# 4. priprav .env
copy .env.example .env      # Windows
# cp .env.example .env      # macOS/Linux
# ...a vyplň TELEGRAM_BOT_TOKEN (CHAT_ID doplníš po /start)

# 5. spusti
python bot.py
```

V Telegrame napíš botovi `/start`, skopíruj Chat ID do `.env`, a bota reštartuj.
Otestuj napr. `/pridaj dnes 15:00 test` a `/dnes`.

> 💡 Tip na test naplánovaných správ: doraz vieš skontrolovať tak, že si pridáš
> úlohu s časom o ~65 minút a počkáš na 60-minútové upozornenie, alebo si dočasne
> zmeníš čas v `bot.py` (napr. `job_morning` na najbližšiu minútu).

---

## 4️⃣ Nasadenie na Railway.app (zadarmo)

Railway free tier stačí – bot beží ako „worker" bez potreby webového portu.

**A) Nahraj kód na GitHub**
1. Vytvor si repozitár na github.com (napr. `telegram-reminder-bot`).
2. Nahraj doň všetky súbory **okrem `.env`** (ten je v `.gitignore`).

```bash
git init
git add .
git commit -m "reminder bot"
git branch -M main
git remote add origin https://github.com/TVOJE_MENO/telegram-reminder-bot.git
git push -u origin main
```

**B) Vytvor projekt na Railway**
1. Choď na **railway.app** → prihlás sa cez GitHub.
2. **New Project → Deploy from GitHub repo** → vyber svoj repozitár.
3. Railway sám nájde `requirements.txt` aj `Procfile` a spustí `worker: python bot.py`.

**C) Nastav premenné (Environment Variables)**
V projekte otvor **Variables** a pridaj:
- `TELEGRAM_BOT_TOKEN` = tvoj token
- `CHAT_ID` = tvoje chat id

Ulož – Railway bota automaticky reštartuje a bot beží 24/7. ✅

> ⚠️ **Dôležité o databáze:** Railway má pri redeploy „efemérny" disk – SQLite
> súbor sa môže vymazať pri novom nasadení. Ak chceš, aby úlohy prežili aj redeploy,
> pridaj v Railway **Volume** a nastav `DB_PATH` na cestu vo volume
> (napr. `/data/reminder.db`). Pre osobné použitie a testovanie to netreba riešiť hneď.

> 💤 Railway free tier má mesačný limit hodín. Ak by ti dochádzali,
> alternatíva je **Render.com** → *Background Worker* s rovnakým `python bot.py`.

---

## Súbory v projekte

- `bot.py` – celý bot
- `requirements.txt` – knižnice
- `Procfile` – povie Railway, ako bota spustiť
- `.env.example` – vzor konfigurácie (skopíruj na `.env`)
- `.gitignore` – aby sa `.env` a databáza nedostali na GitHub
