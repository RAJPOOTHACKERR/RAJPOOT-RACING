"""Logic tests — seedha chalao: python tests/test_logic.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from logic import (apply_delta, clamp_delta, clean_for_voice, decay_mood,
                   limit_left, mood_label, parse_reply, split_reply)

fails = []


def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    if not cond:
        fails.append(name)


# Mood delta clamp
check("delta -25 clamp -15", clamp_delta(-25) == -15)
check("delta +50 clamp +10", clamp_delta(50) == 10)
check("delta ghalat value 0", clamp_delta("abc") == 0)
check("mood 0 se neeche nahi", apply_delta(5, -15) == 0)
check("mood 100 se upar nahi", apply_delta(95, 10) == 100)

# Mood decay
check("naraz mood waqt se theek", decay_mood(20, 10) == 40)
check("khush mood normal ki taraf", decay_mood(95, 5) == 85)
check("decay 70 par rukta hai", decay_mood(60, 100) == 62)  # 70 tak, phir 24h+ miss -8
check("12h khamoshi miss", decay_mood(70, 12) == 66)
check("24h khamoshi zyada miss", decay_mood(70, 24) == 62)
check("chhota gap koi tabdeeli nahi", decay_mood(70, 0.5) == 70)

# Mood label
check("label khush", mood_label(90)[0] == "bohat khush")
check("label naraz", mood_label(20)[0] == "bohat naraz")

# Limits
check("free 50", limit_left(False, False, 0) == 50)
check("free khatam", limit_left(False, False, 50) == 0)
check("vip 500", limit_left(False, True, 100) == 400)
check("owner unlimited", limit_left(True, False, 9999) is None)

# Reply parse
check("sahi JSON", parse_reply('{"reply":"hii jaan","mood_delta":5}') == ("hii jaan", 5))
check("code fence JSON", parse_reply('```json\n{"reply":"acha?","mood_delta":-3}\n```') == ("acha?", -3))
check("toota JSON", parse_reply('{"reply":"uff yaar","mood_delta":-20')[0] == "uff yaar")
check("toota JSON delta clamp", parse_reply('{"reply":"uff","mood_delta":-20')[1] == -15)
check("plain text", parse_reply("hmm acha") == ("hmm acha", 0))
check("kharab JSON None", parse_reply('{"xyz":')[0] is None)
check("khali None", parse_reply("")[0] is None)
check("JSON ke aas paas text", parse_reply('ye lo {"reply":"salam","mood_delta":2} bas') == ("salam", 2))

# Split + voice clean
check("split 3", split_reply("a|||b|||c|||d") == ["a", "b", "c"])
check("split 1", split_reply("sirf ek") == ["sirf ek"])
check("voice clean emoji", "💗" not in clean_for_voice("hii jaan 💗 kaise ho?"))

print("\n", "SAB PASS ✅" if not fails else f"FAIL: {fails}")
sys.exit(1 if fails else 0)
