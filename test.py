import os
import time 
import feedparser
from google import genai

# 1. Configurazione base (Sostituisci con la tua chiave se non usi il file .env)
API_KEY = os.environ.get("GEMINI_API_KEY", "AQ.Ab8RN6JMrzl5o_4iqWQZdrDRr5Obd-HkUjWtjw_NDTX9xxegsA")
FEED_URL = "https://rss.arxiv.org/rss/cs"
MAX_DA_VALUTARE_CON_AI = 5  # Quanti articoli filtrati far leggere a Gemini

# Parole chiave per scremare subito i 500+ paper di arXiv (costo 0, istantaneo)
KEYWORDS = [
    "enterprise", "production", "deployment", "retail", "catalog",
    "governance", "maturity", "compliance", "ai act", "gdpr", "privacy",
    "supply chain", "logistics", "freight", "forecasting", "financial",
    "banking", "audit", "industrial", "maintenance", "workflow"
]

client = genai.Client(api_key=API_KEY)

print(f"1. Scarico il feed da: {FEED_URL}...")
feed = feedparser.parse(FEED_URL)
print(f"   Trovati {len(feed.entries)} articoli totali nel feed.\n")

# Fase A: Pre-filtro locale per parole chiave
candidati = []
for entry in feed.entries:
    testo_ricerca = f"{entry.get('title', '')} {entry.get('summary', '')}".lower()
    if any(kw in testo_ricerca for kw in KEYWORDS):
        candidati.append(entry)

print(f"2. Pre-filtro keyword: {len(candidati)} articoli pertinenti su {len(feed.entries)}.")
print(f"   Ne passo fino a {MAX_DA_VALUTARE_CON_AI} a Gemini per la valutazione...\n")

articoli_approvati = []

# Fase B: Valutazione e sintesi con AI
for i, entry in enumerate(candidati[:MAX_DA_VALUTARE_CON_AI], 1):
    titolo = entry.get("title", "Senza titolo").replace("\n", " ")
    link = entry.get("link", "#")
    abstract = entry.get("summary", "")

    print(f"[{i}/{min(len(candidati), MAX_DA_VALUTARE_CON_AI)}] Valuto: {titolo[:65]}...")

    prompt = f"""
    Sei un analista tecnologico che seleziona paper scientifici per un manager interessato a:
    1. Casi d'uso reali e applicazioni aziendali/industriali dell'AI (non mainstream).
    2. Data governance, data maturity, qualità del dato, sicurezza/permessi e compliance normativa (es. EU AI Act, GDPR).
    3. Ottimizzazione operativa, logistica, supply chain o finanza.

    Leggi questo abstract. Se riguarda SOLO teoria matematica astratta, robotica fisica pura, grafica 3D/video o benchmark generici senza ricadute pratiche aziendali, rispondi SOLO: SCARTA.
    Altrimenti, sintetizzalo in italiano in 3 punti schematici usando tag HTML (<b> e <br>):
    • <b>Ambito e Problema:</b> quale sfida aziendale, normativa o operativa affronta.<br>
    • <b>Approccio/Soluzione:</b> quale architettura, framework o modello propone.<br>
    • <b>Valore Pratico:</b> risultati misurati, risparmi o implicazioni concrete.

    Titolo: {titolo}
    Abstract: {abstract}
    """

    try:
        risposta = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=prompt
        )
        testo_ai = risposta.text.strip()

        if "SCARTA" in testo_ai.upper() and len(testo_ai) < 25:
            print("   -> Esito: SCARTATO dall'AI.\n")
        else:
            print("   -> Esito: APPROVATO!\n")
            articoli_approvati.append({
                "titolo": titolo,
                "link": link,
                "sintesi": testo_ai
            })

        time.sleep(2)

    except Exception as e:
        print(f"   -> Errore API Gemini: {e}\n")

# Fase C: Generazione HTML
html_output = """
<!DOCTYPE html>
<html lang="it">
<head>
    <meta charset="UTF-8">
    <title>Report MVP - Feed AI</title>
    <style>
        body { font-family: -apple-system, BlinkMacSystemFont, sans-serif; max-width: 780px; margin: 40px auto; padding: 0 20px; color: #222; line-height: 1.6; }
        h1 { color: #1a365d; border-bottom: 2px solid #e2e8f0; padding-bottom: 10px; }
        .card { background: #f8fafc; border-left: 4px solid #3182ce; padding: 16px; margin-bottom: 20px; border-radius: 4px; }
        .card a { font-size: 18px; font-weight: bold; color: #2b6cb0; text-decoration: none; }
        .card a:hover { text-decoration: underline; }
        .sintesi { margin-top: 10px; font-size: 15px; }
    </style>
</head>
<body>
    <h1>Report MVP - Selezioni arXiv</h1>
"""

if not articoli_approvati:
    html_output += "<p>Nessun articolo approvato in questo giro.</p>"
else:
    for art in articoli_approvati:
        html_output += f"""
        <div class="card">
            <a href="{art['link']}" target="_blank">{art['titolo']}</a>
            <div class="sintesi">{art['sintesi']}</div>
        </div>
        """

html_output += "</body></html>"

with open("mvp_report.html", "w", encoding="utf-8") as f:
    f.write(html_output)

print(f"Fatto! Approvati {len(articoli_approvati)} articoli. Apri 'mvp_report.html' per leggerli.")

