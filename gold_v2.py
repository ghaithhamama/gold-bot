# -*- coding: utf-8 -*-
"""
فريق مراقبة الذهب - تنبيهات على تلغرام (مكتبات بايثون الأساسية فقط)

  python3 gold_team.py --chat-id   لمعرفة رقم المحادثة
  python3 gold_team.py --test      رسالة تجربة
  python3 gold_team.py --demo      تجربة التحليل ببيانات وهمية (بدون إنترنت)
  python3 gold_team.py             تشغيل الفريق
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE, "config.env")
STATE_FILE = os.path.join(BASE, "state.json")

INTERVAL_MIN = 15       # حجم الشمعة بالدقائق
CHECK_EVERY = 300       # الفحص كل 5 دقائق (ضمن الحد المجاني)
SPIKE_PCT = 0.4         # تنبيه إذا تحرك السعر هذه النسبة خلال ساعة
BREAKOUT_BARS = 48      # 48 شمعة = 12 ساعة
NEWS_EVERY = 900        # الأخبار كل 15 دقيقة
NEWS_WORDS = ["الفيدرالي", "الفائدة", "التضخم", "باول", "الوظائف",
              "حرب", "عقوبات", "قياسي", "انهيار", "قفز", "هبوط حاد"]


def load_config():
    cfg = {}
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    cfg[k.strip()] = v.strip()
    for k in ("TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID", "TWELVEDATA_KEY"):
        cfg[k] = os.environ.get(k, cfg.get(k, ""))
    return cfg


def http_get(url, data=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read()


def telegram(cfg, method, params=None):
    url = "https://api.telegram.org/bot%s/%s" % (cfg["TELEGRAM_TOKEN"], method)
    data = urllib.parse.urlencode(params or {}).encode()
    return json.loads(http_get(url, data))


def send(cfg, text):
    telegram(cfg, "sendMessage", {"chat_id": cfg["TELEGRAM_CHAT_ID"], "text": text})


# ---------- الموظف 1: جامع الأسعار ----------
def get_candles(cfg):
    q = urllib.parse.urlencode({
        "symbol": "XAU/USD", "interval": "%dmin" % INTERVAL_MIN,
        "outputsize": 200, "timezone": "UTC", "apikey": cfg["TWELVEDATA_KEY"]})
    d = json.loads(http_get("https://api.twelvedata.com/time_series?" + q))
    if "values" not in d:
        raise RuntimeError("Twelve Data: %s" % d.get("message", "رد غير متوقع"))
    rows = [{"time": datetime.strptime(v["datetime"], "%Y-%m-%d %H:%M:%S"),
             "high": float(v["high"]), "low": float(v["low"]),
             "close": float(v["close"])} for v in d["values"]]
    return rows[::-1]   # من الأقدم للأحدث


# ---------- حسابات ----------
def ema(values, n):
    k = 2.0 / (n + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def rsi(closes, n=14):
    diffs = [b - a for a, b in zip(closes, closes[1:])]
    gain = sum(max(d, 0) for d in diffs[:n]) / n
    loss = sum(max(-d, 0) for d in diffs[:n]) / n
    for d in diffs[n:]:
        gain = (gain * (n - 1) + max(d, 0)) / n
        loss = (loss * (n - 1) + max(-d, 0)) / n
    if loss == 0:
        return 100.0 if gain else 50.0
    return 100 - 100 / (1 + gain / loss)


# كل محلل يرجع قائمة: (مفتاح, اتجاه, رسالة)
# ---------- الموظف 2: مراقب الحركة المفاجئة ----------
def spike_watcher(rows):
    bars = 60 // INTERVAL_MIN
    old, new = rows[-1 - bars]["close"], rows[-1]["close"]
    pct = (new - old) / old * 100
    if abs(pct) < SPIKE_PCT:
        return []
    side = 1 if pct > 0 else -1
    return [("spike%d" % side, side, "⚡ حركة سريعة: %+.2f%% خلال ساعة" % pct)]


# ---------- الموظف 3: المحلل الفني ----------
def technical_analyst(rows):
    c = [r["close"] for r in rows]
    out = []
    fast, slow = ema(c, 20), ema(c, 50)
    if fast[-2] <= slow[-2] and fast[-1] > slow[-1]:
        out.append(("cross_up", 1, "📈 تقاطع صاعد EMA20 فوق EMA50"))
    if fast[-2] >= slow[-2] and fast[-1] < slow[-1]:
        out.append(("cross_down", -1, "📉 تقاطع هابط EMA20 تحت EMA50"))
    r = rsi(c)
    if r >= 70:
        out.append(("rsi_high", -1, "🔥 RSI = %.0f تشبع شرائي" % r))
    if r <= 30:
        out.append(("rsi_low", 1, "🧊 RSI = %.0f تشبع بيعي" % r))
    return out


# ---------- الموظف 4: محلل الدعم والمقاومة ----------
def levels_analyst(rows):
    prev = rows[-1 - BREAKOUT_BARS:-1]
    high = max(r["high"] for r in prev)
    low = min(r["low"] for r in prev)
    close = rows[-1]["close"]
    if close > high:
        return [("break_up", 1, "🚀 اختراق المقاومة %.2f" % high)]
    if close < low:
        return [("break_down", -1, "🔻 كسر الدعم %.2f" % low)]
    return []


# ---------- الموظف 5: مراقب الأخبار ----------
def news_watcher(state):
    q = urllib.parse.urlencode({"q": "أسعار الذهب when:1d", "hl": "ar",
                                "gl": "AE", "ceid": "AE:ar"})
    root = ET.fromstring(http_get("https://news.google.com/rss/search?" + q))
    first_run = "news" not in state
    seen = state.setdefault("news", [])
    fresh = []
    for item in root.iter("item"):
        title, link = item.findtext("title", ""), item.findtext("link", "")
        if title in seen:
            continue
        seen.append(title)
        if not first_run and any(w in title for w in NEWS_WORDS):
            fresh.append("📰 %s\n%s" % (title, link))
    state["news"] = seen[-500:]
    return fresh[:3]


# ---------- المدير: يجمع آراء الفريق ----------
def manager(rows, state):
    signals = spike_watcher(rows) + technical_analyst(rows) + levels_analyst(rows)
    now = time.time()
    sent = state.setdefault("sent", {})
    # لا يتكرر نفس التنبيه خلال ساعتين
    new = [s for s in signals if now - sent.get(s[0], 0) > 7200]
    if not new:
        return None
    for key, _, _ in new:
        sent[key] = now
    score = sum(s[1] for s in signals)
    verdict = "ميل صاعد 🟢" if score > 0 else "ميل هابط 🔴" if score < 0 else "إشارات متضاربة ⚪"
    return "🥇 الذهب XAU/USD: %.2f$\n\n%s\n\nخلاصة المدير: %s\n⚠️ تنبيه آلي وليس نصيحة استثمارية" % (
        rows[-1]["close"], "\n".join(s[2] for s in new), verdict)


# ---------- الموظف 6: موظف الصفقات ----------
def atr(rows, n=14):
    tr = [max(r["high"] - r["low"], abs(r["high"] - p["close"]), abs(r["low"] - p["close"]))
          for p, r in zip(rows, rows[1:])]
    return sum(tr[-n:]) / n


def trader(rows, state):
    """صفقة واحدة مفتوحة كحد أقصى. يرجع قائمة رسائل."""
    stats = state.setdefault("stats", {"win": 0, "loss": 0})
    t = state.get("trade")
    out = []
    if t:
        for r in rows:
            if r["time"].isoformat() <= t["time"]:
                continue
            d = t["side"]
            worst = r["low"] if d > 0 else r["high"]
            best = r["high"] if d > 0 else r["low"]
            result = None
            # إذا لمس الوقف والهدف بنفس الشمعة نحسبها بالأسوأ
            if (worst - t["sl"]) * d <= 0:
                if t["hit1"]:
                    result, text = "win", "رجع السعر لنقطة الدخول بعد الهدف الأول"
                else:
                    result, text = "loss", "❌ ضرب وقف الخسارة %.2f" % t["sl"]
            elif (best - t["tp2"]) * d >= 0:
                result, text = "win", "🏆 تحقق الهدف الثاني %.2f" % t["tp2"]
            elif not t["hit1"] and (best - t["tp1"]) * d >= 0:
                t["hit1"], t["sl"] = True, t["entry"]
                out.append("🎯 تحقق الهدف الأول %.2f\nانقل وقف الخسارة إلى الدخول %.2f" % (t["tp1"], t["entry"]))
            t["time"] = r["time"].isoformat()
            if result:
                stats[result] += 1
                out.append("%s\n\nالسجل: %d رابحة / %d خاسرة" % (text, stats["win"], stats["loss"]))
                state["trade"] = None
                return out
        return out

    # نحلل آخر شمعة مكتملة فقط
    done = rows[:-1]
    c = [r["close"] for r in done]
    trend = 1 if ema(c, 20)[-1] > ema(c, 50)[-1] else -1
    triggers = spike_watcher(done) + levels_analyst(done)
    triggers += [s for s in technical_analyst(done) if s[0].startswith("cross")]
    strength = rsi(c)
    for side in (1, -1):
        if side != trend or not any(s[1] == side for s in triggers):
            continue
        if (side == 1 and strength >= 75) or (side == -1 and strength <= 25):
            continue
        entry, risk = rows[-1]["close"], 1.5 * atr(done)
        state["trade"] = {"side": side, "entry": entry, "sl": entry - side * risk,
                          "tp1": entry + side * risk, "tp2": entry + side * 2 * risk,
                          "hit1": False, "time": rows[-1]["time"].isoformat()}
        t = state["trade"]
        out.append("%s الذهب XAU/USD\n\nالدخول: %.2f\nوقف الخسارة: %.2f\nالهدف 1: %.2f\nالهدف 2: %.2f\n\n⚠️ إشارة آلية غير مجربة وليست نصيحة استثمارية"
                   % ("🟢 صفقة شراء" if side == 1 else "🔴 صفقة بيع", entry, t["sl"], t["tp1"], t["tp2"]))
    return out


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (IOError, ValueError):
        return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)


def run(cfg):
    state, last_news = load_state(), 0
    send(cfg, "✅ فريق الذهب بدأ المراقبة")
    print("الفريق يعمل... للإيقاف: Control + C")
    while True:
        try:
            rows = get_candles(cfg)
            # إذا السوق مغلق تكون البيانات قديمة فلا نحلل
            if datetime.utcnow() - rows[-1]["time"] < timedelta(minutes=45):
                msg = manager(rows, state)
                if msg:
                    send(cfg, msg)
                print(datetime.now().strftime("%H:%M"), "السعر:", rows[-1]["close"])
            else:
                print(datetime.now().strftime("%H:%M"), "السوق مغلق")
        except Exception as e:
            print("خطأ بالأسعار:", str(e).replace(cfg["TELEGRAM_TOKEN"], "***"))
        if time.time() - last_news >= NEWS_EVERY:
            try:
                for n in news_watcher(state):
                    send(cfg, n)
                last_news = time.time()
            except Exception as e:
                print("خطأ بالأخبار:", e)
        save_state(state)
        time.sleep(CHECK_EVERY)


def find_chat_id(cfg, state):
    """يعرف رقم المحادثة من آخر من أرسل /start للبوت"""
    if state.get("chat_id"):
        return state["chat_id"]
    try:
        updates = telegram(cfg, "getUpdates")["result"]
    except Exception:
        sys.exit("رمز البوت غير صحيح: تأكد أنه كامل مع الأرقام والنقطتين")
    for u in reversed(updates):
        chat = u.get("message", {}).get("chat", {})
        if chat.get("type") == "private":
            state["chat_id"] = str(chat["id"])
            return state["chat_id"]
    sys.exit("افتح البوت في تلغرام وأرسل له مرحبا ثم أعد التشغيل")


def once(cfg):
    """فحص واحد ثم خروج (للتشغيل المجدول على GitHub)"""
    state = load_state()
    if not cfg["TELEGRAM_CHAT_ID"]:
        cfg["TELEGRAM_CHAT_ID"] = find_chat_id(cfg, state)
        save_state(state)
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        send(cfg, "✅ فريق الذهب متصل ويعمل")
    failed = False
    try:
        rows = get_candles(cfg)
        if datetime.utcnow() - rows[-1]["time"] < timedelta(minutes=45):
            msg = manager(rows, state)
            if msg:
                send(cfg, msg)
            for m in trader(rows, state):
                send(cfg, m)
            print("السعر:", rows[-1]["close"])
        else:
            print("السوق مغلق")
    except Exception as e:
        print("خطأ بالأسعار:", e)
        failed = True
    try:
        for n in news_watcher(state):
            send(cfg, n)
    except Exception as e:
        print("خطأ بالأخبار:", e)
    save_state(state)
    if failed:
        sys.exit(1)


def demo():
    start = datetime(2026, 1, 1)
    rows = []
    for i in range(200):
        p = 2000 + (i % 5) + (max(0, i - 195) * 8)   # قفزة وهمية بالآخر
        rows.append({"time": start + timedelta(minutes=15 * i),
                     "high": p + 1, "low": p - 1, "close": p})
    print("بيانات وهمية للتجربة فقط:\n")
    print(manager(rows, {}))


def main():
    cfg = load_config()
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg == "--demo":
        return demo()
    if not cfg["TELEGRAM_TOKEN"]:
        sys.exit("ضع TELEGRAM_TOKEN في ملف config.env")
    if arg == "--chat-id":
        chats = {u["message"]["chat"]["id"] for u in telegram(cfg, "getUpdates")["result"] if "message" in u}
        return print(chats or "أرسل أي رسالة للبوت أولاً ثم أعد المحاولة")
    if not cfg["TELEGRAM_CHAT_ID"] and arg != "--once":
        sys.exit("ضع TELEGRAM_CHAT_ID في ملف config.env")
    if arg == "--test":
        send(cfg, "👋 تجربة ناجحة")
        return print("تم الإرسال")
    if not cfg["TWELVEDATA_KEY"]:
        sys.exit("ضع TWELVEDATA_KEY في ملف config.env")
    if arg == "--once":
        return once(cfg)
    try:
        run(cfg)
    except KeyboardInterrupt:
        print("\nتوقف الفريق")


if __name__ == "__main__":
    main()
