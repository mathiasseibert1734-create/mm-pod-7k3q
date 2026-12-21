"""Erzeugt kurze Hörproben verschiedener Stimmen in den Ordner hoerproben/."""
import asyncio
import os
from pathlib import Path

import podcast

TEXT = ("Servus und guten Morgen! Hier ist dein Marketing Morning für Montag. "
        "Google hat heute Nacht ein neues Core Update gestartet, und das betrifft vor allem Seiten mit dünnem Content. "
        "Laut Search Engine Land kann der Rollout bis zu zwei Wochen dauern. Was heißt das für dich? "
        "Ranking-Schwankungen jetzt nicht überbewerten, sondern erst nach dem Update auswerten. "
        "Und bei Meta gibt's eine neue KI-Funktion für Anzeigen, die automatisch Varianten deiner Creatives baut.")

OUT = Path("hoerproben")
OUT.mkdir(exist_ok=True)

EDGE = ["de-AT-JonasNeural", "de-AT-IngridNeural", "de-DE-FlorianMultilingualNeural", "de-DE-SeraphinaMultilingualNeural"]
GEMINI = ["Charon", "Puck", "Sulafat", "Kore"]
MODELS = [podcast.CONFIG["gemini_tts_model"], "gemini-3.8-flash-lite-tts", "gemini-3.1-flash-tts-preview"]

for i, v in enumerate(EDGE if os.environ.get("EDGE", "1") == "1" else [], 1):
    try:
        asyncio.run(podcast.speak_edge(TEXT, OUT / f"{i}-edge-{v}.mp3", voice=v))
        print("OK", v)
    except BaseException as e:
        print("XX", v, e)

for i, v in enumerate(GEMINI, len(EDGE) + 1):
    for m in MODELS:
        try:
            podcast.speak_gemini(TEXT, OUT / f"{i}-gemini-{v}.mp3", voice=v, model=m)
            print("OK", v, m)
            break
        except Exception as e:
            print("XX", v, m, e)
