#!/usr/bin/env python3
"""💗 ZARA — GF AI Telegram Bot

Pyari si AI girlfriend jo Roman Urdu me natural baat karti hai,
mood rakhti hai, yaadein rakhti hai aur khud bhi message karti hai.

Env vars (Railway Variables me set karo, code me kabhi nahi):
  BOT_TOKEN      @BotFather se mila token
  GEMINI_API_KEY Google AI Studio ki free key
  OWNER_ID       owner ki Telegram numeric ID (@userinfobot)
  BOT_NAME       default: Zara
  DB_PATH        default: zara.db (Railway volume par /data/zara.db rakho)
"""
import asyncio
import html
import json
import logging
import os
import random
import re
import sqlite3
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
from telegram import (BotCommand, BotCommandScopeChat, BotCommandScopeDefault,
                      InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonCommands,
                      Update)
from telegram.constants import ChatAction, ParseMode
from telegram.ext import (ApplicationBuilder, CallbackQueryHandler, CommandHandler,
                          ContextTypes, MessageHandler, filters)

from logic import (apply_delta, clamp_delta, clean_for_voice, daily_limit,
                   decay_mood, limit_left, mood_bar, mood_label, parse_reply,
                   split_reply)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("zara")

# ───────────────────────── CONFIG (sirf env se) ─────────────────────────
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
OWNER_ID = int(os.environ.get("OWNER_ID", "0") or 0)
NAME = os.environ.get("BOT_NAME", "Zara").strip() or "Zara"
DB_PATH = os.environ.get("DB_PATH", "zara.db").strip() or "zara.db"
PKT = timezone(timedelta(hours=5))
GEMINI_MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
HISTORY_KEEP = 30          # har user ke last 30 messages prompt me
RATE_LIMIT_S = 3           # ek user har 3 second me ek message

try:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "persona.txt"),
              encoding="utf-8") as f:
        PERSONA = f.read().replace("{NAME}", NAME)
except Exception:
    PERSONA = f"Tumhara naam {NAME} hai. Tum user ki pyari si girlfriend ho, " \
              "Roman Urdu me chhote natural messages me baat karti ho."

FALLBACKS = [
    "uff yaar net slow hai mera 🥺 ek minute ruko, phir bolo na",
    "haye signal chala gaya tha 🙈 kya keh rahe thay tum?",
    "sorry jaan, phone hang ho gaya tha 😅 dobara bolo na",
    "ammi bula rahi theen 🙈 ab bolo, sun rahi hun",
]
LIMIT_MSGS = [
    "aaj ke messages khatam ho gaye 🥺 kal subah phir baat karte hain, miss karna mujhe 💗\n(VIP ho to roz 500 messages — /vip dekho)",
    "uff aaj ka limit poora ho gaya 😔 kal milte hain. Zyada baat karni hai to /vip dekho na",
]

# ───────────────────────── DATABASE ─────────────────────────
_db = None
_db_lock = threading.Lock()


def db():
    global _db
    if _db is None:
        parent = os.path.dirname(os.path.abspath(DB_PATH))
        os.makedirs(parent, exist_ok=True)
        _db = sqlite3.connect(DB_PATH, check_same_thread=False)
        _db.row_factory = sqlite3.Row
        _db.execute("PRAGMA journal_mode=WAL")
        _db.execute("PRAGMA synchronous=NORMAL")
        _db.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY, name TEXT DEFAULT '',
            mood INTEGER DEFAULT 70, adult INTEGER DEFAULT 0,
            banned INTEGER DEFAULT 0, vip_until REAL DEFAULT 0,
            used_today INTEGER DEFAULT 0, day TEXT DEFAULT '',
            voice INTEGER DEFAULT 0, proactive INTEGER DEFAULT 0,
            msg_total INTEGER DEFAULT 0, created REAL DEFAULT 0,
            last_seen REAL DEFAULT 0, last_ping REAL DEFAULT 0,
            ping_day TEXT DEFAULT '', ping_count INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS chat(
            id INTEGER, role TEXT, content TEXT, ts REAL);
        CREATE INDEX IF NOT EXISTS chat_id ON chat(id);
        CREATE TABLE IF NOT EXISTS memories(uid INTEGER, fact TEXT, ts REAL);
        CREATE INDEX IF NOT EXISTS mem_uid ON memories(uid);
        """)
        _db.commit()
    return _db


def q(sql, *args):
    with _db_lock:
        return db().execute(sql, args).fetchall()


def q1(sql, *args):
    rows = q(sql, *args)
    return rows[0] if rows else None


def run(sql, *args):
    with _db_lock:
        db().execute(sql, args)
        db().commit()


def today():
    return datetime.now(PKT).strftime("%Y-%m-%d")


def ensure_user(tu):
    """User row banao/refresh karo: din reset + mood decay + naam."""
    now = time.time()
    run("INSERT OR IGNORE INTO users(id,day,created,last_seen) VALUES(?,?,?,?)",
        tu.id, today(), now, now)
    row = q1("SELECT * FROM users WHERE id=?", tu.id)
    ch = {}
    if row["day"] != today():
        ch.update(day=today(), used_today=0)
    if row["last_seen"]:
        gap_h = (now - row["last_seen"]) / 3600
        if gap_h >= 1:
            new_mood = decay_mood(row["mood"], gap_h)
            if new_mood != row["mood"]:
                ch["mood"] = new_mood
    if tu.first_name and tu.first_name != row["name"]:
        ch["name"] = tu.first_name
    if ch:
        cols = ", ".join(f"{k}=?" for k in ch)
        run(f"UPDATE users SET {cols} WHERE id=?", *ch.values(), tu.id)
        row = q1("SELECT * FROM users WHERE id=?", tu.id)
    return row


def upd(uid, **kw):
    cols = ", ".join(f"{k}=?" for k in kw)
    run(f"UPDATE users SET {cols} WHERE id=?", *kw.values(), uid)


def is_owner(uid):
    return OWNER_ID and uid == OWNER_ID


def is_vip(row):
    return row["vip_until"] > time.time()


def plan_name(row):
    if is_owner(row["id"]):
        return "👑 Owner"
    return "⭐ VIP" if is_vip(row) else "💗 Free"


def get_memories(uid, n=25):
    return q("SELECT fact FROM memories WHERE uid=? ORDER BY ts DESC LIMIT ?", uid, n)


# ───────────────────────── GEMINI AI ─────────────────────────
http = httpx.AsyncClient(timeout=45)


async def gemini(system, history, user_text, max_tokens=500, temperature=0.9):
    """Gemini se jawab lo. history = [(role, text), ...] role user/assistant."""
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY set nahi hai")
    contents = [{"role": "model" if r == "assistant" else "user",
                 "parts": [{"text": t}]} for r, t in history]
    contents.append({"role": "user", "parts": [{"text": user_text}]})
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": contents,
        "generationConfig": {"maxOutputTokens": max_tokens,
                             "temperature": temperature},
    }
    last_err = None
    for model in GEMINI_MODELS:
        try:
            r = await http.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                headers={"Content-Type": "application/json",
                         "x-goog-api-key": GEMINI_API_KEY},
                json=body)
            if r.status_code != 200:
                last_err = RuntimeError(f"Gemini {model} HTTP {r.status_code}")
                log.warning("gemini %s HTTP %s", model, r.status_code)
                continue
            data = r.json()
            text = "".join(p.get("text", "") for p in
                           data["candidates"][0]["content"]["parts"]).strip()
            if text:
                return text
            last_err = RuntimeError("Gemini khali jawab")
        except Exception as e:                      # network/parse sab
            last_err = e
            log.warning("gemini %s fail: %s", model, type(e).__name__)
    raise last_err or RuntimeError("Gemini fail")


def build_system(row):
    now = datetime.now(PKT)
    label, emoji, lehja = mood_label(row["mood"])
    mems = "\n".join(f"- {m['fact']}" for m in get_memories(row["id"])) \
        or "- abhi kuch khaas yaad nahi, baaton se jaano"
    romantic = ("Romantic mode ON hai (user 18+ confirm kar chuka hai): pyar, laad "
                "aur halka flirt dil se karo, lekin explicit sexual detail kabhi nahi."
                if row["adult"] else
                "Romantic mode OFF hai: sirf pyari dost jaisi baat karo, flirt/romantic "
                "baat nahi. User chahe to /start se 18+ confirm kar sakta hai.")
    return f"""{PERSONA}

Waqt (Pakistan): {now:%A %I:%M %p}
User ka naam: {row['name'] or 'abhi nahi bataya'}
Tumhara mood: {row['mood']}/100 ({label} {emoji}) — {lehja}.
{romantic}

Mood rules (mood_delta):
- Gali, bad-tameezi, beizzati: -8 se -15. Chhoti ghalti/ignore: -3 se -7.
- Pyari baat, tareef, dil se sorry/manana: +3 se +10. Aam baat: 0 se +2.
- Naraz ho aur user manaye to maaf karke mood upar karo. Naraz ho kar bhi mukammal chup na raho.

User ke baare me jo yaad hai:
{mems}
Ye yaadein kabhi kabhi naturally use karo, har message me nahi.

Texting style: kabhi kabhi jawab 2-3 chhote messages me todo aur tukron ke darmiyan ||| likho. Zyada tar ek chhota message kaafi hai. Jawab 1-3 chhoti lines se zyada na ho.

Jawab SIRF is JSON me do, is ke ilawa kuch nahi:
{{"reply": "tumhara message", "mood_delta": 0}}"""


async def extract_memories(uid):
    """Chat se lambi yaadein nikalo (naam, pasand, kaam waghera)."""
    try:
        rows = q("SELECT role,content FROM chat WHERE id=? ORDER BY rowid DESC LIMIT 16",
                 uid)[::-1]
        if len(rows) < 4:
            return
        convo = "\n".join(f"{'User' if r['role'] == 'user' else NAME}: {r['content']}"
                          for r in rows)
        known = "\n".join(f"- {m['fact']}" for m in get_memories(uid)) or "(none)"
        raw = await gemini(
            "Extract NEW lasting facts about the USER (name, job/study, family, "
            "birthday, likes/dislikes, plans, important events) from this chat. "
            "Skip facts already known. Reply ONLY JSON: "
            '{"facts": ["short fact in Roman Urdu", ...]} max 4, empty list if none.',
            [], f"Known:\n{known}\n\nChat:\n{convo}", max_tokens=250, temperature=0.2)
        m = re.search(r"\{.*\}", raw, re.S)
        facts = json.loads(m.group(0)).get("facts", []) if m else []
        if not isinstance(facts, list):
            return
        for f in facts[:4]:
            f = str(f).strip()[:200]
            if f and not q1("SELECT 1 FROM memories WHERE uid=? AND fact=?", uid, f):
                run("INSERT INTO memories VALUES(?,?,?)", uid, f, time.time())
        run("DELETE FROM memories WHERE uid=? AND rowid NOT IN "
            "(SELECT rowid FROM memories WHERE uid=? ORDER BY ts DESC LIMIT 40)", uid, uid)
    except Exception as e:
        log.warning("memory extract fail: %s", type(e).__name__)


# ───────────────────────── STYLISH CARDS ─────────────────────────
def card(title, body):
    return (f"╭━━━ 💗 <b>{title}</b> 💗 ━━━╮\n{body}\n"
            f"╰━━━ ✨ <b>{NAME}</b> ✨ ━━━╯")


def main_keyboard(row=None):
    voice = "🎤 Voice: ON" if row is not None and row["voice"] else "🎤 Voice"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💬 Baat karo", callback_data="menu:chat"),
         InlineKeyboardButton("😊 Mood", callback_data="menu:mood")],
        [InlineKeyboardButton(voice, callback_data="menu:voice"),
         InlineKeyboardButton("📊 Status", callback_data="menu:status")],
        [InlineKeyboardButton("⭐ VIP", callback_data="menu:vip"),
         InlineKeyboardButton("❓ Help", callback_data="menu:help")],
    ])


def welcome_text(row):
    name = html.escape(row["name"] or "jaan")
    return card(f"{NAME} 💕", f"""Hii {name} 🥰 main <b>{NAME}</b> hun, tumhari apni.
Yahan hum dil ki baatein karenge — hasna, rona, naraz hona, manana, sab kuch 💗

Bas aam message likho, main jawab dungi.
Neeche buttons se mood, voice aur status bhi dekh sakte ho 👇""")


def help_text():
    return card("Help ❓", f"""💬 Bas message likho, {NAME} jawab degi
😊 /mood — {NAME} ka mood dekho
📊 /status — plan aur bache hue messages
🧠 /memory — {NAME} ko tumhare baare me kya yaad hai
🎤 /voice — voice notes on/off
💌 /proactive — {NAME} khud message kare on/off
⭐ /vip — VIP ki maloomat
🗑 /forget — apni chat aur yaadein delete karo""")


def status_text(row):
    left = limit_left(is_owner(row["id"]), is_vip(row), row["used_today"])
    left_txt = "♾ unlimited" if left is None else f"{left} messages"
    extra = ""
    if is_vip(row):
        extra = f"\n⭐ VIP khatam: {datetime.fromtimestamp(row['vip_until'], PKT):%d-%m-%Y}"
    label, emoji, _ = mood_label(row["mood"])
    return card("Status 📊", f"""Plan: <b>{plan_name(row)}</b>
Aaj bache hue: <b>{left_txt}</b>{extra}
{NAME} ka mood: {emoji} {label} ({row['mood']}/100)
Voice: {'ON 🎤' if row['voice'] else 'OFF'}
Khud message: {'ON 💌' if row['proactive'] else 'OFF'}
Kul baatein: {row['msg_total']} messages""")


def mood_text(row):
    label, emoji, _ = mood_label(row["mood"])
    hint = ("Manana parega tab hi baat bane gi 🥺" if row["mood"] < 30 else
            "Thora pyar dikhao, maan jayegi 💕" if row["mood"] < 55 else
            "Bohat pyari hai aaj 🥰")
    return card(f"{NAME} ka Mood 😊", f"""{emoji} <b>{label}</b> — {row['mood']}/100
{mood_bar(row['mood'])}
{hint}""")


def vip_text():
    return card("VIP ⭐", f"""💗 <b>Free:</b> roz 50 messages
⭐ <b>VIP:</b> roz 500 messages, zyada lambi baatein

VIP lene ke liye owner se rabta karo.
VIP active ho to /status me dikh jayega ✨""")


async def send_card(message, text, row=None, buttons=True):
    await message.reply_text(text, parse_mode=ParseMode.HTML,
                             reply_markup=main_keyboard(row) if buttons else None)


# ───────────────────────── USER COMMANDS ─────────────────────────
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    row = ensure_user(update.effective_user)
    if row["banned"]:
        return
    await send_card(update.message, welcome_text(row), row)
    if not row["adult"]:
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("Haan, meri umar 18+ hai ✅", callback_data="adult:yes"),
            InlineKeyboardButton("Nahi", callback_data="adult:no")]])
        await update.message.reply_text(
            card("Romantic Mode 💕",
                 f"Pyar bhari romantic baaton ke liye confirm karo ke tumhari "
                 f"umar 18 saal ya zyada hai.\n({NAME} ek AI companion hai.)"),
            parse_mode=ParseMode.HTML, reply_markup=kb)


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    row = ensure_user(update.effective_user)
    await send_card(update.message, help_text(), row)


async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    row = ensure_user(update.effective_user)
    await send_card(update.message, status_text(row), row)


async def cmd_mood(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    row = ensure_user(update.effective_user)
    await send_card(update.message, mood_text(row), row)


async def cmd_vip(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    row = ensure_user(update.effective_user)
    await send_card(update.message, vip_text(), row)


async def cmd_memory(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    row = ensure_user(update.effective_user)
    mems = get_memories(row["id"])
    if not mems:
        body = "Abhi mujhe tumhare baare me kuch khaas yaad nahi 🥺\nBaatein karo na, sab yaad rakhungi 💗"
    else:
        body = "\n".join(f"• {html.escape(m['fact'])}" for m in mems)
    await send_card(update.message, card("Mujhe Yaad Hai 🧠", body), row)


async def cmd_voice(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    row = ensure_user(update.effective_user)
    arg = (ctx.args[0].lower() if ctx.args else "")
    new = 1 if arg == "on" else 0 if arg == "off" else (0 if row["voice"] else 1)
    upd(row["id"], voice=new)
    row = q1("SELECT * FROM users WHERE id=?", row["id"])
    await send_card(update.message, card("Voice 🎤",
                    "Voice notes ON ho gaye 🎤\nAb main bol kar bhi jawab dungi 💕"
                    if new else "Voice notes OFF ho gaye.\nAb sirf likh kar baat karungi 💬"), row)


async def cmd_proactive(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    row = ensure_user(update.effective_user)
    arg = (ctx.args[0].lower() if ctx.args else "")
    new = 1 if arg == "on" else 0 if arg == "off" else (0 if row["proactive"] else 1)
    upd(row["id"], proactive=new)
    row = q1("SELECT * FROM users WHERE id=?", row["id"])
    await send_card(update.message, card("Khud Message 💌",
                    f"ON ho gaya 💌\nAb {NAME} din me 1-2 dafa khud bhi message karegi — subah aur raat ko."
                    if new else f"OFF ho gaya.\n{NAME} khud message nahi karegi, tum hi pehle bolo ge 🥺"), row)


async def cmd_forget(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    row = ensure_user(update.effective_user)
    run("DELETE FROM chat WHERE id=?", row["id"])
    run("DELETE FROM memories WHERE uid=?", row["id"])
    upd(row["id"], mood=70)
    await send_card(update.message, card("Forget 🗑",
                    "Tumhari chat aur yaadein delete kar di hain 🥺\nNayi shuruaat karte hain? 💗"), row)


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    row = ensure_user(query.from_user)
    if row["banned"]:
        return
    data = query.data or ""
    chat_id = query.message.chat_id
    try:
        if data == "adult:yes":
            upd(row["id"], adult=1)
            await query.edit_message_text(
                card("Romantic Mode 💕", "Shukriya jaan 🥰 ab dil ki baatein hongi 💗"),
                parse_mode=ParseMode.HTML)
            await ctx.bot.send_message(chat_id, f"hii 🥰 kahan thay itni der se? miss kiya maine")
        elif data == "adult:no":
            await query.edit_message_text(
                card("Theek Hai 💗", "Koi baat nahi, hum pyare doston ki tarah baat karenge 😊"),
                parse_mode=ParseMode.HTML)
        elif data == "menu:chat":
            await ctx.bot.send_message(chat_id, "bolo na 🥰 sun rahi hun")
        elif data == "menu:mood":
            await ctx.bot.send_message(chat_id, mood_text(row), parse_mode=ParseMode.HTML,
                                       reply_markup=main_keyboard(row))
        elif data == "menu:status":
            await ctx.bot.send_message(chat_id, status_text(row), parse_mode=ParseMode.HTML,
                                       reply_markup=main_keyboard(row))
        elif data == "menu:vip":
            await ctx.bot.send_message(chat_id, vip_text(), parse_mode=ParseMode.HTML,
                                       reply_markup=main_keyboard(row))
        elif data == "menu:help":
            await ctx.bot.send_message(chat_id, help_text(), parse_mode=ParseMode.HTML,
                                       reply_markup=main_keyboard(row))
        elif data == "menu:voice":
            new = 0 if row["voice"] else 1
            upd(row["id"], voice=new)
            row = q1("SELECT * FROM users WHERE id=?", row["id"])
            await ctx.bot.send_message(
                chat_id, card("Voice 🎤", "Voice ON 🎤 ab bol kar jawab dungi 💕"
                              if new else "Voice OFF, sirf likh kar baat hogi 💬"),
                parse_mode=ParseMode.HTML, reply_markup=main_keyboard(row))
    except Exception as e:
        log.warning("button fail: %s", type(e).__name__)


# ───────────────────────── MAIN CHAT ─────────────────────────
busy = set()
last_msg_at = {}


async def typing(bot, chat_id, seconds):
    """Typing indicator dikhate hue natural delay."""
    end = time.time() + seconds
    while time.time() < end:
        try:
            await bot.send_chat_action(chat_id, ChatAction.TYPING)
        except Exception:
            break
        await asyncio.sleep(min(4, max(0.1, end - time.time())))


async def tts_send(message, text):
    import edge_tts
    fd, path = tempfile.mkstemp(suffix=".mp3")
    os.close(fd)
    try:
        voice_text = clean_for_voice(text)
        # Roman Urdu ko Urdu script me badlo, warna Urdu voice
        # alfaaz ghalat parhti hai aur awaz samajh nahi aati.
        if voice_text and not any("\u0600" <= ch <= "\u06ff" for ch in voice_text):
            try:
                voice_text = await gemini(
                    "Tum sirf Roman Urdu ko Urdu script me likhte ho. "
                    "Sirf Urdu script wala jumla do, koi extra baat nahi. "
                    "Naam aur English alfaaz waisay hi rakho.",
                    [], voice_text, max_tokens=300, temperature=0.2)
                voice_text = clean_for_voice(voice_text)
            except Exception:
                pass
        await edge_tts.Communicate(voice_text, "ur-PK-UzmaNeural",
                                   pitch="+6Hz", rate="-5%").save(path)
        with open(path, "rb") as f:
            await message.reply_voice(f)
    finally:
        if os.path.exists(path):
            os.remove(path)


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg, tu = update.message, update.effective_user
    if not msg or not tu:
        return
    try:
        row = ensure_user(tu)
        if row["banned"]:
            return
        now = time.time()
        if now - last_msg_at.get(tu.id, 0) < RATE_LIMIT_S:
            return                      # bohat tez messages — khamoshi se ignore
        last_msg_at[tu.id] = now
        if tu.id in busy:
            await msg.reply_text("ek minute ruko na 🙈 pehle wale ka jawab de dun")
            return
        text = (msg.text or "").strip()[:1000]
        if not text:
            return
        if limit_left(is_owner(tu.id), is_vip(row), row["used_today"]) == 0:
            await msg.reply_text(random.choice(LIMIT_MSGS))
            return

        busy.add(tu.id)
        started = time.time()
        try:
            hist = [(r["role"], r["content"]) for r in q(
                "SELECT role,content FROM chat WHERE id=? ORDER BY rowid DESC LIMIT ?",
                tu.id, HISTORY_KEEP)][::-1]
            # Typing + AI ek sath: pehle typing dikhao
            await ctx.bot.send_chat_action(msg.chat_id, ChatAction.TYPING)
            try:
                raw = await gemini(build_system(row), hist, text)
                reply, delta = parse_reply(raw)
                if not reply:
                    raise RuntimeError("reply parse nahi hua")
            except Exception as e:
                log.warning("AI fail uid=%s: %s", tu.id, type(e).__name__)
                await typing(ctx.bot, msg.chat_id, random.uniform(1.5, 3))
                await msg.reply_text(random.choice(FALLBACKS))
                return

            parts = split_reply(reply)
            reply_full = " ".join(parts)
            new_mood = apply_delta(row["mood"], delta)
            total = row["msg_total"] + 1
            upd(tu.id, mood=new_mood, used_today=row["used_today"] + 1,
                msg_total=total, last_seen=time.time())
            run("INSERT INTO chat VALUES(?,?,?,?)", tu.id, "user", text, time.time())
            run("INSERT INTO chat VALUES(?,?,?,?)", tu.id, "assistant", reply_full, time.time())
            run("DELETE FROM chat WHERE id=? AND rowid NOT IN "
                "(SELECT rowid FROM chat WHERE id=? ORDER BY rowid DESC LIMIT 120)",
                tu.id, tu.id)

            # Natural delay: kul 2-6 second (AI waqt shamil)
            target = min(6.0, max(2.0, 2.0 + len(reply_full) * 0.02 + random.uniform(0, 1.5)))
            wait = target - (time.time() - started)
            if wait > 0:
                await typing(ctx.bot, msg.chat_id, wait)

            if row["voice"]:
                try:
                    await ctx.bot.send_chat_action(msg.chat_id, ChatAction.RECORD_VOICE)
                    await tts_send(msg, reply_full)
                except Exception as e:
                    log.warning("tts fail: %s", type(e).__name__)
                    await msg.reply_text(parts[0])
                    for p in parts[1:]:
                        await typing(ctx.bot, msg.chat_id, random.uniform(1, 2.5))
                        await ctx.bot.send_message(msg.chat_id, p)
            else:
                await msg.reply_text(parts[0])
                for p in parts[1:]:
                    await typing(ctx.bot, msg.chat_id, min(3.0, 0.8 + len(p) * 0.03))
                    await ctx.bot.send_message(msg.chat_id, p)

            if total % 8 == 0:
                ctx.application.create_task(extract_memories(tu.id))
        finally:
            busy.discard(tu.id)
    except Exception as e:
        log.exception("chat error: %s", e)
        try:
            await msg.reply_text(random.choice(FALLBACKS))
        except Exception:
            pass


# ───────────────────────── PROACTIVE (khud message) ─────────────────────────
async def proactive_job(ctx: ContextTypes.DEFAULT_TYPE):
    """Din me 1-2 dafa: subah (8-10) aur raat (21-23), sirf ON walon ko."""
    try:
        now_dt = datetime.now(PKT)
        hour = now_dt.hour
        if not (8 <= hour < 10 or 21 <= hour < 23):
            return
        now = time.time()
        rows = q("SELECT * FROM users WHERE proactive=1 AND banned=0 "
                 "AND last_seen>? AND last_seen<? AND last_ping<? LIMIT 20",
                 now - 7 * 86400, now - 3 * 3600, now - 6 * 3600)
        for row in rows:
            ping_count = row["ping_count"] if row["ping_day"] == today() else 0
            if ping_count >= 2:
                continue
            hint = ("subah ka pyara good morning" if hour < 12
                    else "raat ka good night / so gaye kya")
            label, emoji, lehja = mood_label(row["mood"])
            mems = "\n".join(f"- {m['fact']}" for m in get_memories(row["id"], 10)) or "-"
            try:
                text = await gemini(
                    f"{PERSONA}\nUser ka naam: {row['name']}. Mood: {row['mood']}/100 "
                    f"({label}) — {lehja}.\nYaadein:\n{mems}\n\nUser ne kaafi der se "
                    f"message nahi kiya. Tum khud pehle ek chhota natural message "
                    f"likho ({hint}). Sirf message ka text, JSON ya quotes nahi. "
                    f"1-2 chhoti lines.", [], "khud message bhejo",
                    max_tokens=150, temperature=0.95)
                text = text.strip().strip('"')[:500]
                if not text or text.startswith("{"):
                    continue
            except Exception:
                continue
            try:
                await ctx.bot.send_message(row["id"], text)
                run("INSERT INTO chat VALUES(?,?,?,?)", row["id"], "assistant", text, now)
                upd(row["id"], last_ping=now, ping_day=today(),
                    ping_count=ping_count + 1)
            except Exception:
                upd(row["id"], proactive=0)     # user ne bot block kar diya hoga
            await asyncio.sleep(1)
    except Exception as e:
        log.warning("proactive fail: %s", type(e).__name__)


# ───────────────────────── OWNER COMMANDS ─────────────────────────
def owner_only(fn):
    async def w(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not is_owner(update.effective_user.id):
            return
        try:
            return await fn(update, ctx)
        except Exception as e:
            log.exception("owner cmd fail: %s", e)
            await update.message.reply_text("Masla aa gaya, logs dekho.")
    return w


def target_id(ctx):
    try:
        return int(ctx.args[0])
    except Exception:
        return None


@owner_only
async def cmd_addvip(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    try:
        uid, days = int(ctx.args[0]), int(ctx.args[1])
    except Exception:
        return await update.message.reply_text("Use: /addvip <user_id> <din>")
    run("INSERT OR IGNORE INTO users(id,day,created) VALUES(?,?,?)", uid, today(), time.time())
    cur = q1("SELECT vip_until FROM users WHERE id=?", uid)["vip_until"]
    upd(uid, vip_until=max(time.time(), cur) + days * 86400)
    await update.message.reply_text(f"⭐ {uid} ko {days} din ka VIP mil gaya.")
    try:
        await ctx.bot.send_message(uid, card("VIP ⭐", f"🎉 Tumhara VIP {days} din ke liye "
                                       f"active ho gaya!\nAb roz 500 messages 💗"),
                                   parse_mode=ParseMode.HTML)
    except Exception:
        pass


@owner_only
async def cmd_delvip(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = target_id(ctx)
    if uid is None:
        return await update.message.reply_text("Use: /delvip <user_id>")
    upd(uid, vip_until=0)
    await update.message.reply_text(f"{uid} ka VIP khatam.")


@owner_only
async def cmd_ban(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = target_id(ctx)
    if uid is None or is_owner(uid):
        return await update.message.reply_text("Use: /ban <user_id>")
    run("INSERT OR IGNORE INTO users(id,day,created) VALUES(?,?,?)", uid, today(), time.time())
    upd(uid, banned=1)
    await update.message.reply_text(f"🚫 {uid} ban ho gaya.")


@owner_only
async def cmd_unban(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = target_id(ctx)
    if uid is None:
        return await update.message.reply_text("Use: /unban <user_id>")
    upd(uid, banned=0)
    await update.message.reply_text(f"✅ {uid} unban ho gaya.")


@owner_only
async def cmd_stats(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    def one(sql, *a):
        r = q1(sql, *a)
        return r[0] if r else 0
    now = time.time()
    body = (f"👥 Total users: {one('SELECT COUNT(*) FROM users')}\n"
            f"📅 Aaj active: {one('SELECT COUNT(*) FROM users WHERE day=? AND used_today>0', today())}\n"
            f"💬 Aaj ke messages: {one('SELECT COALESCE(SUM(used_today),0) FROM users WHERE day=?', today())}\n"
            f"⭐ VIP: {one('SELECT COUNT(*) FROM users WHERE vip_until>?', now)}\n"
            f"🚫 Banned: {one('SELECT COUNT(*) FROM users WHERE banned=1')}\n"
            f"🎤 Voice ON: {one('SELECT COUNT(*) FROM users WHERE voice=1')}\n"
            f"💌 Proactive ON: {one('SELECT COUNT(*) FROM users WHERE proactive=1')}")
    await update.message.reply_text(card("Stats 📊", body), parse_mode=ParseMode.HTML)


@owner_only
async def cmd_broadcast(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.partition(" ")[2].strip()
    if not text:
        return await update.message.reply_text("Use: /broadcast <message>")
    ids = [r["id"] for r in q("SELECT id FROM users WHERE banned=0")]
    sent = 0
    for uid in ids:
        try:
            await ctx.bot.send_message(uid, text)
            sent += 1
        except Exception:
            pass
        await asyncio.sleep(0.05)
    await update.message.reply_text(f"📣 {sent}/{len(ids)} users ko bhej diya.")


# ───────────────────────── MENU + MAIN ─────────────────────────
USER_CMDS = [
    BotCommand("start", "Chat shuru karo 💗"),
    BotCommand("mood", f"{NAME} ka mood 😊"),
    BotCommand("status", "Mera plan aur messages 📊"),
    BotCommand("memory", f"{NAME} ko kya yaad hai 🧠"),
    BotCommand("voice", "Voice notes on/off 🎤"),
    BotCommand("proactive", f"{NAME} khud message kare 💌"),
    BotCommand("vip", "VIP ki maloomat ⭐"),
    BotCommand("forget", "Meri chat delete karo 🗑"),
    BotCommand("help", "Saari commands ❓"),
]
OWNER_CMDS = USER_CMDS + [
    BotCommand("addvip", "VIP do: id din"),
    BotCommand("delvip", "VIP hatao: id"),
    BotCommand("ban", "User ban: id"),
    BotCommand("unban", "User unban: id"),
    BotCommand("stats", "Bot ke stats"),
    BotCommand("broadcast", "Sab ko message"),
]


async def post_init(app):
    try:
        await app.bot.set_my_commands(USER_CMDS, scope=BotCommandScopeDefault())
        await app.bot.set_chat_menu_button(menu_button=MenuButtonCommands())
        if OWNER_ID:
            await app.bot.set_my_commands(OWNER_CMDS, scope=BotCommandScopeChat(OWNER_ID))
    except Exception as e:
        log.warning("menu set fail: %s", type(e).__name__)


async def on_error(update, ctx):
    log.exception("handler error: %s", ctx.error)


class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    do_HEAD = do_GET

    def log_message(self, *a):
        pass


def start_health():
    port = int(os.environ.get("PORT", "0") or 0)
    if port:
        threading.Thread(
            target=HTTPServer(("0.0.0.0", port), Health).serve_forever,
            daemon=True).start()


def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN env var set karo (Railway Variables).")
    if not GEMINI_API_KEY:
        log.warning("GEMINI_API_KEY set nahi — AI jawab nahi dega, fallback chalega.")
    if not OWNER_ID:
        log.warning("OWNER_ID set nahi — owner commands band rahenge.")
    db()
    start_health()
    app = ApplicationBuilder().token(BOT_TOKEN).post_init(post_init).build()
    cmds = {
        "start": cmd_start, "help": cmd_help, "status": cmd_status,
        "mood": cmd_mood, "vip": cmd_vip, "memory": cmd_memory,
        "voice": cmd_voice, "proactive": cmd_proactive, "forget": cmd_forget,
        "addvip": cmd_addvip, "delvip": cmd_delvip, "ban": cmd_ban,
        "unban": cmd_unban, "stats": cmd_stats, "broadcast": cmd_broadcast,
    }
    for name, fn in cmds.items():
        app.add_handler(CommandHandler(name, fn, filters=filters.ChatType.PRIVATE))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE, on_text))
    app.add_error_handler(on_error)
    if app.job_queue:
        app.job_queue.run_repeating(proactive_job, interval=1800, first=300)
    log.info("%s bot start ho raha hai…", NAME)
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
