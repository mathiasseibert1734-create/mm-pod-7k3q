"""Erzeugt eine Folge des privaten Marketing-News-Podcasts.

Ablauf: RSS sammeln -> filtern -> Gemini schreibt Sprechskript -> edge-tts macht MP3
-> feed.xml wird neu gebaut. Alles landet im Ordner "site" (wird auf GitHub Pages gehostet).

Umgebungsvariablen:
  GEMINI_API_KEY  (Pflicht)
  SITE_URL        z. B. https://name.github.io/repo  (Pflicht)
  FORCE=1         Folge auch bauen, wenn es heute schon eine gibt / Wochenende ist
"""
import asyncio
import base64
import subprocess
import tempfile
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

Vorlieben des Hörers (haben Vorrang vor den Regeln oben, z. B. bei Länge und Themen):
{vorlieben}

Antworte als JSON mit genau diesen Feldern:
{{"title": "kurzer Folgentitel mit dem wichtigsten Thema",
  "script": "das komplette Sprechskript",
  "used": [Liste der Nummern der Meldungen, die du verwendet hast]}}

Meldungen:
{meldungen}
"""


def gemini(prompt, as_json):
    body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.7}}
    if as_json:
        body["generationConfig"]["responseMimeType"] = "application/json"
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
                text = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
                if as_json:
                    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
                    return model, json.loads(text)
                return model, text
            except Exception as e:
                last_error = e
                log(f"  ! {model} Versuch {attempt + 1}: {e}")
                time.sleep(20 * (attempt + 1))
    raise SystemExit(f"Gemini hat nicht geklappt: {last_error}")


def write_script(items, datum, prefs):
    meldungen = "\n".join(
        f"[{i}] ({it['source']}) {it['title']} — {it['summary']}" for i, it in enumerate(items)
    )
    prompt = PROMPT.format(datum=datum, meldungen=meldungen, vorlieben=prefs or "(noch keine)")
    for _ in range(2):
        model, data = gemini(prompt, as_json=True)
        if len(data.get("script", "")) >= 500:
            log(f"  Skript von {model}: {len(data['script'].split())} Wörter")
            return data
        log("  ! Skript zu kurz, neuer Versuch")
    raise SystemExit("Skript zu kurz")


# ---------------------------------------------------------------- Feedback
PREFS_FILE = ROOT / "vorlieben.md"
PREFS_PROMPT = """Du pflegst die Vorlieben-Datei für einen privaten Marketing-News-Podcast.
Sie beschreibt, was der Hörer mag und nicht mag (Themen, Quellen, Länge, Stil, Tiefe).

Aktuelle Datei:
---
{aktuell}
---

Neues Feedback des Hörers (gesprochen, kann Tippfehler haben):
---
{feedback}
---

Schreib die Datei neu: neues Feedback einarbeiten, bei Widersprüchen gewinnt das neuere Feedback,
Doppeltes zusammenfassen, konkrete Anweisungen formulieren. Kurze Stichpunkte mit "- ",
höchstens 250 Wörter, auf Deutsch. Gib NUR den neuen Dateiinhalt zurück, ohne Einleitung."""


def gh_api(method, path, **kw):
    return requests.request(
        method, f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}{path}",
        headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                 "Accept": "application/vnd.github+json"},
        timeout=30, **kw)


def process_feedback():
    """Liest offene Feedback-Issues, aktualisiert vorlieben.md und schließt die Issues."""
    prefs = PREFS_FILE.read_text(encoding="utf-8").strip() if PREFS_FILE.exists() else ""
    if not os.environ.get("GITHUB_TOKEN") or not os.environ.get("GITHUB_REPOSITORY"):
        return prefs
    try:
        r = gh_api("GET", "/issues", params={"state": "open", "per_page": 50})
        r.raise_for_status()
        issues = [i for i in r.json() if "pull_request" not in i
                  and i["title"].lower().startswith("feedback")
                  and i["user"]["login"].lower() == os.environ["GITHUB_REPOSITORY_OWNER"].lower()]
    except Exception as e:
        log(f"  ! Feedback konnte nicht gelesen werden: {e}")
        return prefs
    if not issues:
        log("Kein neues Feedback.")
        return prefs
    issues.sort(key=lambda i: i["created_at"])
    feedback = "\n\n".join(f"[{i['created_at'][:10]}] {i['title']}\n{i['body'] or ''}" for i in issues)
    log(f"{len(issues)} neues Feedback, aktualisiere Vorlieben ...")
    try:
        _, new_prefs = gemini(PREFS_PROMPT.format(aktuell=prefs or "(leer)", feedback=feedback), as_json=False)
    except (Exception, SystemExit) as e:
        log(f"  ! Vorlieben nicht aktualisiert, probiere es beim nächsten Lauf: {e}")
        return prefs
    PREFS_FILE.write_text(new_prefs.strip() + "\n", encoding="utf-8")
    for i in issues:
        gh_api("POST", f"/issues/{i['number']}/comments",
               json={"body": "Danke! Übernommen in vorlieben.md, gilt ab der nächsten Folge."})
        gh_api("PATCH", f"/issues/{i['number']}", json={"state": "closed"})
    return new_prefs.strip()


# ---------------------------------------------------------------- Sprache
async def speak_edge(text, out_path, voice=None):
    for attempt in range(3):
        try:
            await edge_tts.Communicate(text, voice or CONFIG["voice"], rate=CONFIG["speech_rate"]).save(str(out_path))
            return
        except Exception as e:
            log(f"  ! edge-tts Versuch {attempt + 1}: {e}")
            await asyncio.sleep(15)
    raise SystemExit("Text-to-Speech hat nicht geklappt")


def split_text(text, limit=2500):
    """Teilt das Skript an Satzenden in Stücke, die Gemini TTS sicher verarbeitet."""
    parts, cur = [], ""
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        if cur and len(cur) + len(sentence) > limit:
            parts.append(cur)
            cur = ""
        cur = (cur + " " + sentence).strip()
    if cur:
        parts.append(cur)
    return parts


def speak_gemini(text, out_path, voice=None, model=None):
    voice = voice or CONFIG["gemini_voice"]
    model = model or CONFIG["gemini_tts_model"]
    pcm = b""
    for n, chunk in enumerate(split_text(text), 1):
        body = {
            "contents": [{"parts": [{"text": f"{CONFIG['tts_style']}\n\n{chunk}"}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
            },
        }
        for attempt in range(4):
            try:
                r = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"], "Content-Type": "application/json"},
                    json=body, timeout=300)
                if r.status_code != 200:
                    raise RuntimeError(f"{r.status_code}: {r.text[:200]}")
                pcm += base64.b64decode(r.json()["candidates"][0]["content"]["parts"][0]["inlineData"]["data"])
                break
            except Exception as e:
                log(f"  ! Gemini TTS Teil {n} Versuch {attempt + 1}: {e}")
                if attempt == 3:
                    raise RuntimeError("Gemini TTS fehlgeschlagen") from e
                time.sleep(30 * (attempt + 1))
    with tempfile.NamedTemporaryFile(suffix=".pcm") as raw:
        raw.write(pcm)
        raw.flush()
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "s16le", "-ar", "24000", "-ac", "1",
                        "-i", raw.name, "-b:a", "64k", str(out_path)], check=True)


def speak(text, out_path):
    if CONFIG.get("tts_engine") == "gemini":
        try:
            speak_gemini(text, out_path)
            return
        except Exception as e:
            log(f"  ! Gemini-Stimme ging nicht ({e}), nehme Ersatzstimme")
    asyncio.run(speak_edge(text, out_path))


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
    prefs = process_feedback()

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
    data = write_script(items, datum, prefs)

    stamp = now_vienna.strftime("%Y-%m-%d-%H%M")
    mp3 = EPISODES_DIR / f"{stamp}.mp3"
    log("Erzeuge Audio ...")
    speak(data["script"], mp3)
    seconds = int(MP3(str(mp3)).info.length)
    log(f"  MP3 fertig: {seconds // 60}:{seconds % 60:02d} Min")

    used = [items[i] for i in data.get("used", []) if isinstance(i, int) and 0 <= i < len(items)]
    notes = f"Feedback: {site_url}/feedback.html  |  Quellen: " + "; ".join(f"{u['source']}: {u['title']}" for u in used)
    notes_html = "<p>Quellen:</p><ul>" + "".join(
        f'<li><a href="{esc(u["link"])}">{esc(u["source"])}: {esc(u["title"])}</a></li>' for u in used
    ) + "</ul>" + f'<p><a href="{site_url}/feedback.html?folge={now_vienna:%d.%m.}">Feedback zu dieser Folge geben</a></p>'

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
