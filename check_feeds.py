"""Prüft alle Quellen aus config.json (plus optionale Test-URLs als Argumente)."""
import json, sys
import feedparser, requests
from podcast import HEADERS

urls = [(f["name"], f["url"]) for f in json.load(open("config.json", encoding="utf-8"))["feeds"]]
urls += [("Test", u) for u in sys.argv[1:]]
for name, url in urls:
    try:
        r = requests.get(url, timeout=20, headers=HEADERS)
        n = len(feedparser.parse(r.content).entries)
        print(f"{'OK ' if r.ok and n else 'XX '} {r.status_code} {n:3d} Einträge  {name}  {url}")
    except Exception as e:
        print(f"XX  Fehler {name} {url}: {e}")
