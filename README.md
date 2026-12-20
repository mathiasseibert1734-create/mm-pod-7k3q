# Marketing Morning (privater Podcast)

Werktags erzeugt GitHub Actions automatisch eine Folge (fertig vor 7:30 Wien-Zeit).

- `config.json`: Quellen (RSS), Stimme, Sprechtempo, Gemini-Modelle, Anzahl gespeicherter Folgen
- `podcast.py`: RSS sammeln, Skript mit Gemini, MP3 mit edge-tts, Feed bauen
- `.github/workflows/podcast.yml`: Zeitplan (Mo–Fr, 2 Starts für Sommer/Winterzeit)
- Feed-Adresse: `https://<benutzername>.github.io/<repo>/feed.xml`

Benötigtes Secret: `GEMINI_API_KEY` (Settings → Secrets and variables → Actions).
Manuell starten: Actions → „Podcast-Folge erstellen“ → Run workflow.
