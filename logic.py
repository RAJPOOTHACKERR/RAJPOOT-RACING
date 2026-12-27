"""Zara bot ki pure logic — mood, reply parse, limits.

Ye file telegram/DB par depend nahi karti, is liye test asaan hai.
"""
import json
import re

MOOD_MIN, MOOD_MAX, MOOD_NORMAL = 0, 100, 70
DELTA_MIN, DELTA_MAX = -15, 10          # ek message se mood itna hi badle
FREE_LIMIT, VIP_LIMIT = 50, 500


def clamp_mood(m):
    return max(MOOD_MIN, min(MOOD_MAX, int(round(m))))


def clamp_delta(delta):
    """AI jo mood_delta de, use -15..+10 me band karo (purana -25 bohat zyada tha)."""
    try:
        d = int(delta)
    except (TypeError, ValueError):
        d = 0
    return max(DELTA_MIN, min(DELTA_MAX, d))


def apply_delta(mood, delta):
    return clamp_mood(mood + clamp_delta(delta))


def decay_mood(mood, gap_hours):
    """Waqt ke sath mood ahista normal (70) ki taraf aata hai.

    Lambi khamoshi (12h+) par thora miss/udaas bhi hoti hai — lekin
    narazgi waqt ke sath khud kam hoti hai, hamesha ke liye nahi rehti.
    """
    mood = clamp_mood(mood)
    if gap_hours <= 0:
        return mood
    # Har ghante 2 point normal ki taraf (zyada se zyada 25 point ek dafa)
    step = min(25.0, gap_hours * 2)
    if mood < MOOD_NORMAL:
        mood = min(MOOD_NORMAL, mood + step)
    elif mood > MOOD_NORMAL:
        mood = max(MOOD_NORMAL, mood - step)
    # Lambi khamoshi: miss karna / halki udaasi
    if gap_hours >= 24:
        mood = max(45, mood - 8)
    elif gap_hours >= 12:
        mood = max(50, mood - 4)
    return clamp_mood(mood)


def mood_label(mood):
    """(label, emoji, lehja) — lehja AI prompt me jata hai."""
    m = clamp_mood(mood)
    if m >= 85:
        return "bohat khush", "😍", "bohat pyari aur khush ho, zyada laad aur pyar se baat karo"
    if m >= 70:
        return "khush", "🥰", "pyari aur narm lehje me baat karo, halka sa flirt theek hai"
    if m >= 55:
        return "normal", "😊", "aam pyare lehje me baat karo"
    if m >= 45:
        return "thori udaas", "🥺", "thori udaas/chup ho, chhote jawab do, pyar mile to jaldi maan jao"
    if m >= 30:
        return "naraz", "😒", "naraz ho, halka tanz karo, jaldi mat mano — sachcha sorry/manana mile to narm ho jao"
    if m >= 15:
        return "bohat naraz", "😠", "bohat naraz ho, bohat chhote jawab do, sirf dil se manane par narm ho"
    return "sakht naraz", "😡", "sakht naraz ho, ek-do lafz me jawab do, manana parega tab hi baat bane gi"


def mood_bar(mood):
    filled = clamp_mood(mood) // 10
    return "💗" * filled + "🤍" * (10 - filled)


def daily_limit(is_owner, is_vip):
    if is_owner:
        return 10 ** 9
    return VIP_LIMIT if is_vip else FREE_LIMIT


def limit_left(is_owner, is_vip, used_today):
    lim = daily_limit(is_owner, is_vip)
    if lim >= 10 ** 9:
        return None          # unlimited
    return max(0, lim - int(used_today or 0))


def parse_reply(raw):
    """AI ka jawab saaf karke (reply, mood_delta) deta hai.

    JSON sahi ho, toota ho, code-fence me ho, ya bilkul plain text ho —
    har haal me kuch na kuch reply nikalta hai. Reply na mile to (None, 0).
    """
    if not raw:
        return None, 0
    txt = str(raw).strip()
    txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.M).strip()

    # 1) Poora JSON
    m = re.search(r"\{.*\}", txt, re.S)
    if m:
        try:
            data = json.loads(m.group(0))
            if isinstance(data, dict) and str(data.get("reply") or "").strip():
                return str(data["reply"]).strip(), clamp_delta(data.get("mood_delta", 0))
        except Exception:
            pass

    # 2) Toota JSON — reply wala hissa regex se nikalo
    m = re.search(r'"reply"\s*:\s*"((?:[^"\\]|\\.)*)', txt, re.S)
    if m:
        reply = m.group(1)
        try:
            reply = json.loads('"' + reply + '"')
        except Exception:
            reply = reply.replace("\\n", " ").replace('\\"', '"')
        d = re.search(r'"mood_delta"\s*:\s*(-?\d+)', txt)
        if reply.strip():
            return reply.strip(), clamp_delta(int(d.group(1)) if d else 0)

    # 3) JSON jaisa lagta hai par kuch nahi nikla
    if txt.startswith("{"):
        return None, 0

    # 4) Plain text jawab
    return txt[:1500], 0


def split_reply(reply):
    """||| se tode hue 1-3 chhote messages."""
    parts = [p.strip() for p in str(reply).split("|||") if p.strip()]
    return parts[:3] if parts else [str(reply).strip()]


def clean_for_voice(text):
    """Voice note ke liye emoji/symbols hatao."""
    t = re.sub(r"[^\w\s\.,!?؟،۔'\-]", " ", str(text), flags=re.UNICODE)
    return re.sub(r"\s+", " ", t).strip()[:500]
