#!/usr/bin/env python3
"""
ربات خبری فوتبال تلگرام - نسخه‌ی کاملا رایگان
---------------------------------------------
- خبر از فید RSS منابع انگلیسی
- انتخاب خبرهای مهم با امتیازدهی کلمات کلیدی (بدون هوش مصنوعی پولی)
- ترجمه با Google Translate (کتابخانه deep-translator، بدون کلید API)
- ارسال به کانال تلگرام

اجرا:
    python bot.py            # یک بار اجرا (برای GitHub Actions / cron)
    python bot.py --loop     # اجرای دائمی روی کامپیوتر خودتان
"""

import argparse
import html
import json
import logging
import os
import re
import time

import feedparser
import requests
from deep_translator import GoogleTranslator, MyMemoryTranslator

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ----------------------------- تنظیمات -----------------------------
BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHANNEL = os.environ["TELEGRAM_CHANNEL"]            # مثلا @my_football_news
MIN_SCORE = int(os.getenv("MIN_SCORE", "2"))         # حداقل امتیاز برای انتشار
MAX_POSTS_PER_RUN = int(os.getenv("MAX_POSTS_PER_RUN", "5"))
CHECK_INTERVAL_MIN = int(os.getenv("CHECK_INTERVAL_MIN", "20"))  # فقط برای --loop
SIGNATURE = os.getenv("CHANNEL_SIGNATURE", "")
SEEN_PATH = os.getenv("SEEN_PATH", "seen.json")
# ایمیل دلخواه (لازم نیست واقعی باشد). با دادن آن سقف ترجمه‌ی رایگان MyMemory از ۵ هزار به ۵۰ هزار نویسه در روز می‌رسد
MYMEMORY_EMAIL = os.getenv("MYMEMORY_EMAIL", "").strip() or None

# تیم‌ها و بازیکنان مورد علاقه (با کاما جدا کنید). خبرهای شامل این‌ها امتیاز بیشتری می‌گیرند.
# مثال: FAVORITES="real madrid, barcelona, messi, iran"
FAVORITES = [x.strip().lower() for x in os.getenv("FAVORITES", "").split(",") if x.strip()]

FEEDS = {
    "BBC Sport": "https://feeds.bbci.co.uk/sport/football/rss.xml",
    "The Guardian": "https://www.theguardian.com/football/rss",
    "Sky Sports": "https://www.skysports.com/rss/12040",
    "ESPN": "https://www.espn.com/espn/rss/soccer/news",
}

# ----------------------------- امتیازدهی -----------------------------
# کلمات نشان‌دهنده‌ی خبر قطعی و مهم
STRONG = [
    "confirm", "confirms", "confirmed", "complete", "completes", "completed", "sign", "signs",
    "signed", "signing", "agree", "agrees", "agreed", "official", "hired", "sack", "sacks",
    "officially", "sacked", "fired", "appointed", "announces", "announced", "ruled out",
    "out for", "suspended", "banned", "retires", "retire", "record", "wins", "beat", "beats",
    "defeat", "defeats", "thrash", "thrashes", "hat-trick", "red card", "fined", "sanctioned",
    "relegated", "relegation", "promoted", "champions", "injury", "injured", "dies", "death",
    "champions league", "world cup", "euro 2028", "ballon d'or", "club world cup",
]
# کلمات با اهمیت متوسط
MEDIUM = [
    "goal", "goals", "draw", "derby", "final", "semi-final", "quarter-final", "transfer", "deal",
    "loan", "contract", "extends", "manager", "coach", "captain", "penalty", "premier league",
    "la liga", "serie a", "bundesliga", "ligue 1", "national team", "europa league",
]
# کلمات نشان‌دهنده‌ی شایعه یا محتوای کم‌ارزش
NEGATIVE = [
    "rumour", "rumours", "rumor", "rumors", "gossip", "could", "might", "podcast", "quiz",
    "live", "watch", "how to", "opinion", "predict", "predicted", "prediction", "predictions",
    "ranked", "ranking", "best xi", "fantasy", "betting", "odds", "tips", "tv guide",
    "what time", "talking points", "player ratings", "interview", "column", "analysis",
    "preview", "your questions", "mailbag",
]


def has(word, text):
    return re.search(r"\b" + re.escape(word) + r"\b", text) is not None


def score_item(title, summary):
    t, s = title.lower(), summary.lower()
    score = 0
    score += 2 * min(sum(has(k, t) for k in STRONG), 2)
    score += min(sum(has(k, s) for k in STRONG), 1)
    score += min(sum(has(k, t) for k in MEDIUM), 2)
    score -= 3 * min(sum(has(k, t) for k in NEGATIVE), 2)
    if any(f in t or f in s for f in FAVORITES):
        score += 3
    return score


# ----------------------------- ابزارها -----------------------------
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("football-bot")


def clean_text(raw):
    text = re.sub(r"<[^>]+>", " ", raw or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def shorten(text, limit=300):
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[: end + 1] if end > 80 else cut.rsplit(" ", 1)[0] + "..."


def tokens(title):
    return {w for w in re.findall(r"[a-z']+", title.lower()) if len(w) > 3}


def similar(a, b):
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return False
    return len(ta & tb) / len(ta | tb) >= 0.5


LINGVA_INSTANCES = ["https://lingva.ml", "https://lingva.thedaviddelta.com"]


def _google(text):
    return GoogleTranslator(source="en", target="fa").translate(text)


def _mymemory(text):
    return MyMemoryTranslator(source="en-GB", target="fa-IR", email=MYMEMORY_EMAIL).translate(text[:480])


def _lingva(text):
    from urllib.parse import quote
    last = None
    for base in LINGVA_INSTANCES:
        try:
            r = requests.get(f"{base}/api/v1/en/fa/{quote(text[:480], safe='')}", timeout=20)
            if r.ok and r.json().get("translation"):
                return r.json()["translation"]
        except Exception as e:
            last = e
    raise RuntimeError(f"lingva failed: {last}")


BACKENDS = [("Google", _google), ("MyMemory", _mymemory), ("Lingva", _lingva)]


def translate(text):
    """چند سرویس ترجمه را به ترتیب امتحان می‌کند تا یکی جواب بدهد."""
    if not text:
        return ""
    text = text[:480]
    for name, fn in BACKENDS:
        try:
            out = (fn(text) or "").strip()
            if out and out != text:
                return out
        except Exception as e:
            log.warning("ترجمه با %s ناموفق: %s", name, str(e)[:120])
    return ""


def load_seen():
    if not os.path.exists(SEEN_PATH):
        return None
    with open(SEEN_PATH, encoding="utf-8") as f:
        return json.load(f)


def save_seen(seen):
    with open(SEEN_PATH, "w", encoding="utf-8") as f:
        json.dump(seen[-3000:], f, ensure_ascii=False)


# ----------------------------- فید و تلگرام -----------------------------
def fetch_items():
    items = []
    for source, url in FEEDS.items():
        try:
            feed = feedparser.parse(url, agent="Mozilla/5.0 (football-news-bot)")
        except Exception as e:
            log.warning("خطا در خواندن %s: %s", source, e)
            continue
        for entry in feed.entries[:30]:
            link = entry.get("link")
            uid = entry.get("id") or link
            if not uid or not link:
                continue
            items.append({
                "uid": uid,
                "source": source,
                "title": clean_text(entry.get("title")),
                "summary": clean_text(entry.get("summary")),
                "link": link,
            })
    return items


def esc(s):
    return html.escape(s or "", quote=False)


def send_to_channel(item, title_fa, summary_fa, score):
    emoji = "🔴" if score >= 6 else "⚽"
    parts = [f"{emoji} <b>{esc(title_fa)}</b>"]
    if summary_fa:
        parts.append(esc(summary_fa))
    parts.append(f'🔗 <a href="{html.escape(item["link"], quote=True)}">{esc(item["source"])}</a>')
    if SIGNATURE:
        parts.append(esc(SIGNATURE))
    text = "\n\n".join(parts)[:4096]

    r = requests.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        json={"chat_id": CHANNEL, "text": text, "parse_mode": "HTML"},
        timeout=30,
    )
    if not r.ok:
        log.error("خطای تلگرام: %s %s", r.status_code, r.text)
    r.raise_for_status()


# ----------------------------- اجرای یک دور -----------------------------
def run_once():
    seen = load_seen()
    first_run = seen is None
    seen = seen or []
    seen_set = set(seen)

    new_items = [i for i in fetch_items() if i["uid"] not in seen_set]

    if first_run:
        save_seen([i["uid"] for i in new_items])
        log.info("اجرای اول: %d خبر موجود ثبت شد. از این به بعد فقط خبرهای تازه ارسال می‌شود.", len(new_items))
        return

    if not new_items:
        log.info("خبر تازه‌ای نبود.")
        return

    for it in new_items:
        it["score"] = score_item(it["title"], it["summary"])
    candidates = sorted(
        (i for i in new_items if i["score"] >= MIN_SCORE), key=lambda i: i["score"], reverse=True
    )
    log.info("%d خبر تازه؛ %d خبر امتیاز %d یا بیشتر گرفتند.", len(new_items), len(candidates), MIN_SCORE)
    for it in sorted(new_items, key=lambda i: i["score"], reverse=True)[:8]:
        log.info("  امتیاز %d | %s | %s", it["score"], it["source"], it["title"][:90])

    # حذف خبرهای تکراری (یک ماجرا از چند منبع)
    chosen = []
    for it in candidates:
        if not any(similar(it["title"], c["title"]) for c in chosen):
            chosen.append(it)
    chosen = chosen[:MAX_POSTS_PER_RUN]

    log.info("%d خبر برای ارسال انتخاب شد.", len(chosen))
    retry = set()
    for it in chosen:
        title_fa = translate(it["title"])
        if not title_fa:
            retry.add(it["uid"])  # بعدا دوباره تلاش شود
            continue
        summary_fa = translate(shorten(it["summary"]))
        try:
            send_to_channel(it, title_fa, summary_fa, it["score"])
            log.info("ارسال شد (امتیاز %d): %s", it["score"], title_fa)
            time.sleep(3)
        except Exception as e:
            log.error("ارسال ناموفق: %s", e)
            retry.add(it["uid"])

    seen.extend(i["uid"] for i in new_items if i["uid"] not in retry)
    save_seen(seen)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--loop", action="store_true", help="اجرای دائمی")
    args = parser.parse_args()
    if not args.loop:
        run_once()
        return
    while True:
        try:
            run_once()
        except Exception as e:
            log.exception("خطای غیرمنتظره: %s", e)
        time.sleep(CHECK_INTERVAL_MIN * 60)


if __name__ == "__main__":
    main()
