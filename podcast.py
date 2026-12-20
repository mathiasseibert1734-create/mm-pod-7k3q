"""Erzeugt eine Folge des privaten Marketing-News-Podcasts.

Ablauf: RSS sammeln -> filtern -> Gemini schreibt Sprechskript -> edge-tts macht MP3
-> feed.xml wird neu gebaut. Alles landet im Ordner "site" (wird auf GitHub Pages gehostet).

Umgebungsvariablen:
  GEMINI_API_KEY  (Pflicht)
  SITE_URL        z. B. https://name.github.io/repo  (Pflicht)
  FORCE=1         Folge auch bauen, wenn es heute schon eine gibt / Wochenende ist
"""
import asyncio
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import edge_tts
import feedparser
import requests
from mutagen.mp3 import MP3

ROOT = Path(__file__).resolve().parent
SITE = ROOT / "site"
EPISODES_DIR = SITE / "episodes"
STATE_FILE = SITE / "episodes.json"
VIENNA = ZoneInfo("Europe/Vienna")
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.8",
}


def log(msg):
    print(msg, flush=True)


# ---------------------------------------------------------------- Zustand
def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return []


def save_state(episodes):
    STATE_FILE.write_text(json.dumps(episodes, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- RSS sammeln
def clean_text(raw, limit=500):
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = html.unescape(re.sub(r"\s+", " ", text)).strip()
    return text[:limit]


def collect_news(since_utc):
    items, seen = [], set()
    for feed in CONFIG["feeds"]:
        try:
            resp = requests.get(feed["url"], timeout=20, headers=HEADERS)
            resp.raise_for_status()
            parsed = feedparser.parse(resp.content)
        except Exception as e:  # eine kaputte Quelle soll nicht alles stoppen
            log(f"  ! Quelle übersprungen: {feed['name']} ({e})")
            continue
        count = 0
        for entry in parsed.entries:
            t = entry.get("published_parsed") or entry.get("updated_parsed")
            if not t:
                continue
            published = datetime.fromtimestamp(time.mktime(t), tz=timezone.utc)
            if published < since_utc:
                continue
            title = clean_text(entry.get("title"), 200)
            key = re.sub(r"[^a-z0-9]", "", title.lower())[:60]
            if not title or key in seen:
                continue
            seen.add(key)
            items.append({
                "source": feed["name"],
                "title": title,
                "summary": clean_text(entry.get("summary") or entry.get("description")),
                "link": entry.get("link", ""),
                "published": published.isoformat(),
            })
            count += 1
        log(f"  {feed['name']}: {count} neue Meldungen")
    items.sort(key=lambda x: x["published"], reverse=True)
    return items[: CONFIG["max_items_for_ai"]]


# ---------------------------------------------------------------- Gemini
PROMPT = """Du bist Moderator:in eines privaten, täglichen Podcasts über Online-Marketing für einen
Marketing-Profi aus Wien. Schreib das Sprechskript für die heutige Folge ({datum}).

Regeln:
- Sprache: Deutsch, locker, eine Stimme, du-Form, gut vorlesbar (keine Aufzählungszeichen,
  keine Emojis, keine URLs, keine Markdown-Formatierung, Abkürzungen ausschreiben, wo es beim
  Vorlesen hilft).
- Aufbau: kurzes Intro (1-2 Sätze), dann die 5 bis 8 wichtigsten News nach Relevanz, kurzes Outro.
- Themen: SEO und Google-Updates, Paid Ads (Google, Meta, TikTok), Social Media und Content,
  KI im Marketing. Alles andere (allgemeine Tech-News, Gadgets, Politik) weglassen.
- Doppelte Meldungen zu einem Thema zusammenführen. Unwichtiges weglassen.
- Englische Quellen sinngemäß auf Deutsch erklären, nie wörtlich übersetzen. Pro News kurz die
  Quelle nennen (z. B. "laut Search Engine Land").
- Pro News kurz sagen, warum das für Marketer relevant ist.
- Länge: 800 bis 1300 Wörter (das sind etwa 6 bis 9 Minuten).
- Erfinde nichts, was nicht in den Meldungen steht.

Antworte als JSON mit genau diesen Feldern:
{{"title": "kurzer Folgentitel mit dem wichtigsten Thema",
  "script": "das komplette Sprechskript",
  "used": [Liste der Nummern der Meldungen, die du verwendet hast]}}

Meldungen:
{meldungen}
"""


def write_script(items, datum):
    meldungen = "\n".join(
        f"[{i}] ({it['source']}) {it['title']} — {it['summary']}" for i, it in enumerate(items)
    )
    body = {
        "contents": [{"parts": [{"text": PROMPT.format(datum=datum, meldungen=meldungen)}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.7},
    }
    key = os.environ["GEMINI_API_KEY"]
    last_error = None
    for model in CONFIG["gemini_models"]:
        for attempt in range(3):
            try:
                r = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                    json=body,
                    timeout=300,
                )
                if r.status_code in (429, 500, 503):
                    raise RuntimeError(f"{r.status_code}: {r.text[:200]}")
                if r.status_code == 404:
                    last_error = f"Modell {model} nicht gefunden"
                    log("  ! " + last_error)
                    break
                r.raise_for_status()
                text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
                text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
                data = json.loads(text)
                if len(data.get("script", "")) < 500:
                    raise RuntimeError("Skript zu kurz")
                log(f"  Skript von {model}: {len(data['script'].split())} Wörter")
                return data
            except Exception as e:
                last_error = e
                log(f"  ! {model} Versuch {attempt + 1}: {e}")
                time.sleep(20 * (attempt + 1))
    raise SystemExit(f"Gemini hat nicht geklappt: {last_error}")


# ---------------------------------------------------------------- Sprache
async def speak(text, out_path):
    for attempt in range(3):
        try:
            await edge_tts.Communicate(text, CONFIG["voice"], rate=CONFIG["speech_rate"]).save(str(out_path))
            return
        except Exception as e:
            log(f"  ! TTS Versuch {attempt + 1}: {e}")
            await asyncio.sleep(15)
    raise SystemExit("Text-to-Speech hat nicht geklappt")


# ---------------------------------------------------------------- Feed
def esc(s):
    return html.escape(s or "", quote=True)


def build_feed(episodes, site_url):
    items = []
    for ep in episodes:
        url = f"{site_url}/episodes/{ep['file']}"
        items.append(f"""    <item>
      <title>{esc(ep['title'])}</title>
      <description>{esc(ep['notes'])}</description>
      <content:encoded><![CDATA[{ep['notes_html']}]]></content:encoded>
      <enclosure url="{esc(url)}" length="{ep['bytes']}" type="audio/mpeg"/>
      <guid isPermaLink="false">{esc(ep['file'])}</guid>
      <pubDate>{ep['pubDate']}</pubDate>
      <itunes:duration>{ep['duration']}</itunes:duration>
      <itunes:explicit>false</itunes:explicit>
    </item>""")
    now = format_datetime(datetime.now(timezone.utc))
    feed = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:content="http://purl.org/rss/1.0/modules/content/">
  <channel>
    <title>{esc(CONFIG['podcast_title'])}</title>
    <link>{esc(site_url)}</link>
    <description>{esc(CONFIG['podcast_description'])}</description>
    <language>de-at</language>
    <lastBuildDate>{now}</lastBuildDate>
    <itunes:author>{esc(CONFIG['author'])}</itunes:author>
    <itunes:image href="{esc(site_url)}/cover.png"/>
    <image><url>{esc(site_url)}/cover.png</url><title>{esc(CONFIG['podcast_title'])}</title><link>{esc(site_url)}</link></image>
    <itunes:category text="Business"><itunes:category text="Marketing"/></itunes:category>
    <itunes:explicit>false</itunes:explicit>
    <itunes:block>Yes</itunes:block>
{chr(10).join(items)}
  </channel>
</rss>
"""
    (SITE / "feed.xml").write_text(feed, encoding="utf-8")
    (SITE / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
    (SITE / "index.html").write_text('<!doctype html><meta name="robots" content="noindex">privat\n', encoding="utf-8")


# ---------------------------------------------------------------- Hauptablauf
def main():
    site_url = os.environ["SITE_URL"].rstrip("/")
    force = os.environ.get("FORCE") == "1"
    now_vienna = datetime.now(VIENNA)
    today = now_vienna.strftime("%Y-%m-%d")
    SITE.mkdir(exist_ok=True)
    EPISODES_DIR.mkdir(exist_ok=True)
    episodes = load_state()

    if not force and now_vienna.weekday() >= 5:
        log("Wochenende, keine Folge.")
        return
    if not force and any(ep["date"] == today for ep in episodes):
        log(f"Folge für {today} gibt es schon, fertig.")
        return

    # Zeitraum: seit der letzten Folge (Montag also inkl. Wochenende), mind. 24h, max. 4 Tage
    now_utc = datetime.now(timezone.utc)
    if episodes:
        last = datetime.fromisoformat(episodes[0]["created"])
        since = max(min(last, now_utc - timedelta(hours=24)), now_utc - timedelta(days=4))
    else:
        since = now_utc - timedelta(hours=72 if now_vienna.weekday() == 0 else 24)
    log(f"Sammle News seit {since.astimezone(VIENNA):%a %d.%m. %H:%M} (Wien) ...")
    items = collect_news(since)
    log(f"{len(items)} Meldungen insgesamt")
    if len(items) < 3:
        raise SystemExit("Zu wenige Meldungen gefunden, breche ab.")

    datum = now_vienna.strftime("%A, %d.%m.%Y")
    for en, de in [("Monday", "Montag"), ("Tuesday", "Dienstag"), ("Wednesday", "Mittwoch"),
                   ("Thursday", "Donnerstag"), ("Friday", "Freitag"), ("Saturday", "Samstag"), ("Sunday", "Sonntag")]:
        datum = datum.replace(en, de)
    log("Lasse Skript schreiben ...")
    data = write_script(items, datum)

    stamp = now_vienna.strftime("%Y-%m-%d-%H%M")
    mp3 = EPISODES_DIR / f"{stamp}.mp3"
    log("Erzeuge Audio ...")
    asyncio.run(speak(data["script"], mp3))
    seconds = int(MP3(str(mp3)).info.length)
    log(f"  MP3 fertig: {seconds // 60}:{seconds % 60:02d} Min")

    used = [items[i] for i in data.get("used", []) if isinstance(i, int) and 0 <= i < len(items)]
    notes = "Quellen: " + "; ".join(f"{u['source']}: {u['title']}" for u in used)
    notes_html = "<p>Quellen:</p><ul>" + "".join(
        f'<li><a href="{esc(u["link"])}">{esc(u["source"])}: {esc(u["title"])}</a></li>' for u in used
    ) + "</ul>"

    episodes.insert(0, {
        "date": today,
        "created": now_utc.isoformat(),
        "title": f"{now_vienna:%d.%m.} – {data['title']}",
        "file": mp3.name,
        "bytes": mp3.stat().st_size,
        "duration": f"{seconds // 60}:{seconds % 60:02d}",
        "pubDate": format_datetime(now_utc),
        "notes": notes,
        "notes_html": notes_html,
    })
    # alte Folgen löschen, damit das Repo klein bleibt
    for old in episodes[CONFIG["keep_episodes"]:]:
        (EPISODES_DIR / old["file"]).unlink(missing_ok=True)
    episodes = episodes[: CONFIG["keep_episodes"]]

    save_state(episodes)
    build_feed(episodes, site_url)
    (SITE / "last_script.txt").write_text(data["script"], encoding="utf-8")
    log(f"Fertig: {episodes[0]['title']}")


if __name__ == "__main__":
    sys.exit(main())
