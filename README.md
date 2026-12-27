# 💗 ZARA — GF AI Telegram Bot

Pyari si AI girlfriend jo bilkul insaanon ki tarah Roman Urdu me baat karti hai —
mood rakhti hai, naraz bhi hoti hai, manane par maan bhi jati hai, tumhari baatein
yaad rakhti hai aur kabhi kabhi khud bhi message kar deti hai. 🥰

> 👑 **RAJPOOT HACKER** × **AR-CLASHER**

## ✨ Features

- 💬 **Natural GF chat** — chhote messages, typing indicator, 2–6 second ka natural delay,
  kabhi 1 kabhi 2–3 chhoti lines, tumhari language (Roman Urdu / Urdu / English) follow karti hai
- 😊 **Mood system** — 0–100 mood, har baat par badalta hai, waqt ke sath normal hota hai,
  lambi khamoshi par miss karti hai. `/mood` par stylish card
- 🧠 **Memory** — last 30 messages + lambi yaadein (naam, pasand, kaam). `/memory`, `/forget`
- 🎤 **Voice notes** — `/voice on` karo to Urdu voice me jawab (edge-tts)
- 💌 **Khud message** — `/proactive on` karo to din me 1–2 dafa subah/raat khud message karegi
- ⭐ **Limits** — Free roz 50, VIP roz 500, Owner unlimited. `/status`, `/vip`
- 👑 **Owner commands** — `/addvip`, `/delvip`, `/ban`, `/unban`, `/stats`, `/broadcast`
- 🛡 **18+ gate** — romantic mode sirf 18+ confirm ke baad, explicit content phir bhi nahi

## 🚀 Railway par host karna

1. GitHub repo Railway se connect karo (Nixpacks khud Python pehchan lega).
2. Railway service ki **Variables** me ye set karo:

   | Variable | Value |
   |---|---|
   | `BOT_TOKEN` | @BotFather se mila token |
   | `GEMINI_API_KEY` | Google AI Studio (aistudio.google.com/apikey) ki free key |
   | `OWNER_ID` | Tumhari Telegram numeric ID (@userinfobot se) |
   | `BOT_NAME` | `Zara` (chaaho to badal lo) |
   | `DB_PATH` | `/data/zara.db` (volume ke sath, neeche dekho) |

3. **Data bachane ke liye Volume lagao** (lazmi!): Railway service → Volumes →
   naya volume mount path `/data` par lagao aur `DB_PATH=/data/zara.db` rakho.
   Volume na ho to har deploy/restart par users, mood aur yaadein ur jayengi.
4. Deploy karo. Logs me `Zara bot start ho raha hai…` aana chahiye.
5. Telegram me bot ko `/start` bhejo aur baat shuru karo. 💗

## 🖥 Local chalana

```bash
pip install -r requirements.txt
BOT_TOKEN=... GEMINI_API_KEY=... OWNER_ID=... python bot.py
```

## 📁 Files

| File | Kaam |
|---|---|
| `bot.py` | Poora bot (handlers, Gemini AI, DB, proactive) |
| `logic.py` | Mood/parse/limit ki pure logic (testable) |
| `persona.txt` | Zara ki personality — yahan se badlo |
| `tests/test_logic.py` | Logic tests (`python -m pytest tests/` ya seedha chalao) |
| `Procfile` / `railway.json` | Railway start command |

## ⚠️ Note

- Token aur API key **kabhi code ya GitHub me mat dalo** — sirf Railway Variables me.
- Gemini free tier ki roz ki limit hoti hai; limit khatam ho to Zara pyara sa
  bahana bana degi, error nahi dikhayegi.
- Ye ek AI companion hai, asli insaan nahi.
