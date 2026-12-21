"""Lässt Gemini die Gemini-Hörproben abschreiben (Kontrolle, ob nur der Text gesprochen wird)."""
import base64, glob, os, requests
for f in sorted(glob.glob("hoerproben/*gemini*.mp3"))[:2]:
    body = {"contents": [{"parts": [
        {"inlineData": {"mimeType": "audio/mpeg", "data": base64.b64encode(open(f, "rb").read()).decode()}},
        {"text": "Schreib wortwörtlich ab, was in dieser Aufnahme gesprochen wird."}]}]}
    r = requests.post("https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
                      headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]}, json=body, timeout=120)
    print("DATEI", f, r.status_code)
    print("TEXT", r.json()["candidates"][0]["content"]["parts"][0]["text"] if r.ok else r.text[:300])
