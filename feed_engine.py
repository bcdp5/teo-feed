
import json
import os
import random
import sqlite3
import sys
import time
import urllib.request
import warnings
from datetime import datetime
from urllib.parse import urlparse

import feedparser
import trafilatura
from bs4 import BeautifulSoup
from google import genai
from pydantic import BaseModel

warnings.filterwarnings("ignore", message="SOCKS support in urllib3")

with open("config.json", "r", encoding="utf-8") as f:
    CONFIG = json.load(f)

API_KEY = os.environ.get("GEMINI_API_KEY", "")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
client = genai.Client(api_key=API_KEY)
DB_NAME = "feed_history.db"

class ValutazioneAI(BaseModel):
    esito: str
    ai_score: int
    tags: list[str]
    sintesi: str

def init_db():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS articoli (
            url TEXT PRIMARY KEY,
            titolo TEXT,
            categoria_id TEXT,
            categoria_nome TEXT,
            fonte TEXT,
            data_processamento TEXT,
            stato TEXT,
            score_locale REAL,
            ai_score INTEGER,
            ranking_finale REAL,
            tags TEXT,
            is_serendipity INTEGER,
            sintesi TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS pesi (
            tipo TEXT,
            chiave TEXT,
            peso REAL,
            PRIMARY KEY (tipo, chiave)
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS feedback_applicati (
            issue_id INTEGER PRIMARY KEY,
            url TEXT,
            voto TEXT,
            data_applicazione TEXT
        )
    """)
    conn.commit()
    return conn

def get_mappa_pesi(conn):
    c = conn.cursor()
    c.execute("SELECT tipo, chiave, peso FROM pesi")
    mappa = {"fonte": {}, "tag": {}}
    for tipo, chiave, peso in c.fetchall():
        mappa[tipo][chiave.lower()] = peso
    return mappa

def aggiorna_peso(conn, tipo, chiave, delta):
    cfg = CONFIG["ranking_config"]
    chiave = chiave.lower().strip()
    if not chiave:
        return
    c = conn.cursor()
    c.execute("SELECT peso FROM pesi WHERE tipo = ? AND chiave = ?", (tipo, chiave))
    row = c.fetchone()
    attuale = row[0] if row else cfg["peso_iniziale"]
    nuovo = max(cfg["peso_min"], min(cfg["peso_max"], round(attuale + delta, 3)))
    c.execute("INSERT OR REPLACE INTO pesi (tipo, chiave, peso) VALUES (?, ?, ?)", (tipo, chiave, nuovo))
    conn.commit()

def sincronizza_feedback_github(conn):
    repo = CONFIG.get("github_repo", "")
    if not repo or "TUO_UTENTE" in repo:
        return

    print("Controllo nuovi feedback da GitHub Issues...")
    api_url = f"https://github.com{repo}/issues?labels=feed-feedback&state=open"
    req = urllib.request.Request(api_url, headers={"Accept": "application/vnd.github.v3+json", "User-Agent": "TeoFeedBot"})
    if GITHUB_TOKEN:
        req.add_header("Authorization", f"token {GITHUB_TOKEN}")

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            issues = json.loads(resp.read().decode("utf-8"))

        c = conn.cursor()
        cfg = CONFIG["ranking_config"]

        for issue in issues:
            issue_num = issue["number"]
            c.execute("SELECT 1 FROM feedback_applicati WHERE issue_id = ?", (issue_num,))
            if c.fetchone():
                continue

            body = issue.get("body", "")
            url_votato, voto = "", ""
            for line in body.splitlines():
                if line.startswith("URL:"):
                    url_votato = line.replace("URL:", "").strip()
                elif line.startswith("VOTO:"):
                    voto = line.replace("VOTO:", "").strip().upper()

            if url_votato and voto in ("LIKE", "DISLIKE"):
                delta = cfg["delta_like"] if voto == "LIKE" else cfg["delta_dislike"]
                c.execute("SELECT fonte, tags FROM articoli WHERE url = ?", (url_votato,))
                art = c.fetchone()
                if art:
                    fonte, tags_json = art
                    aggiorna_peso(conn, "fonte", fonte, delta)
                    for t in json.loads(tags_json or "[]"):
                        aggiorna_peso(conn, "tag", t, delta)

                c.execute("INSERT INTO feedback_applicati VALUES (?, ?, ?, ?)",
                          (issue_num, url_votato, voto, datetime.now().strftime("%Y-%m-%d")))
                conn.commit()
                print(f" -> Applicato feedback {voto} da Issue #{issue_num} per {url_votato[:50]}")

                if GITHUB_TOKEN:
                    close_url = f"https://github.com{repo}/issues/{issue_num}"
                    close_req = urllib.request.Request(
                        close_url,
                        data=json.dumps({"state": "closed"}).encode("utf-8"),
                        headers={"Authorization": f"token {GITHUB_TOKEN}", "User-Agent": "TeoFeedBot"},
                        method="PATCH"
                    )
                    urllib.request.urlopen(close_req, timeout=10)
    except Exception as e:
        print(f"   [!] Impossibile leggere GitHub Issues: {e}")

def url_gia_processato(conn, url):
    c = conn.cursor()
    c.execute("SELECT 1 FROM articoli WHERE url = ?", (url,))
    return c.fetchone() is not None

def salva_articolo(conn, data):
    c = conn.cursor()
    c.execute("""
        INSERT OR REPLACE INTO articoli 
        (url, titolo, categoria_id, categoria_nome, fonte, data_processamento, stato, score_locale, ai_score, ranking_finale, tags, is_serendipity, sintesi)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        data["url"], data["titolo"], data["categoria_id"], data["categoria_nome"],
        data["fonte"], data["data_processamento"], data["stato"], data["score_locale"],
        data["ai_score"], data["ranking_finale"], json.dumps(data["tags"], ensure_ascii=False),
        data["is_serendipity"], data["sintesi"]
    ))
    conn.commit()

def espandi_entries(feed_url, entries):
    if "quantocracy" not in feed_url.lower():
        return entries

    articoli_estratti = []
    for entry in entries[:3]:
        html_content = entry["content"][0].get("value", "") if ("content" in entry and entry["content"]) else entry.get("summary", "")
        soup = BeautifulSoup(html_content, "html.parser")
        for col in soup.find_all("div", class_="qo-content-col"):
            link_tag = col.find("a", class_="qo-title")
            desc_tag = col.find("div", class_="qo-description")
            if link_tag and link_tag.get("href"):
                articoli_estratti.append({
                    "title": link_tag.get_text(strip=True),
                    "link": link_tag["href"].strip(),
                    "summary": desc_tag.get_text(strip=True) if desc_tag else ""
                })
    return articoli_estratti

def calcola_score_locale(entry, keywords, mappa_pesi):
    titolo = entry.get("title", "").lower()
    summary = (entry.get("summary", "") or entry.get("description", "")).lower()
    fonte = urlparse(entry.get("link", "")).netloc.replace("www.", "").lower()

    score_base = 0.0
    for kw in keywords:
        kw_l = kw.lower()
        if kw_l in titolo:
            score_base += 2.0
        elif kw_l in summary:
            score_base += 1.0

    for tag_appreso, peso_tag in mappa_pesi["tag"].items():
        if tag_appreso in titolo or tag_appreso in summary:
            score_base += (peso_tag - 1.0) * 2.0

    moltiplicatore_fonte = mappa_pesi["fonte"].get(fonte, CONFIG["ranking_config"]["peso_iniziale"])
    return round(max(0.0, score_base * moltiplicatore_fonte), 2)


def estrai_testo_completo(entry):
    link = entry.get("link", "")
    titolo = entry.get("title", "")
    sommario_rss = entry.get("summary", "") or entry.get("description", "")

    if "arxiv.org" in link:
        return f"Titolo: {titolo}\nAbstract: {sommario_rss}"

    try:
        scaricato = trafilatura.fetch_url(link)
        testo_pulito = trafilatura.extract(scaricato)
        if testo_pulito and len(testo_pulito) > 250:
            return f"Titolo: {titolo}\nTesto: {testo_pulito[:8000]}"
    except Exception:
        pass

    return f"Titolo: {titolo}\nSommario: {sommario_rss}"

def valuta_con_ai(testo, prompt_key):
    istruzioni = CONFIG["prompts"][prompt_key]
    prompt = f"{istruzioni}\n\n---\nCONTENUTO:\n{testo}"
    modelli_da_provare = [CONFIG["modello_gemini"], "gemini-2.5-flash"]

    for modello in modelli_da_provare:
        for tentativo in range(3):
            try:
                risposta = client.models.generate_content(
                    model=modello,
                    contents=prompt,
                    config={
                        "response_mime_type": "application/json",
                        "response_schema": ValutazioneAI,
                    }
                )
                time.sleep(2)
                return json.loads(risposta.text)
            except Exception as e:
                err_str = str(e)
                # Riprova solo su errori temporanei (503 high demand, 429 rate limit, timeout)
                if any(cod in err_str for cod in ["503", "429", "UNAVAILABLE", "RESOURCE_EXHAUSTED", "timeout"]):
                    attesa = 5 * (2 ** tentativo)  # 5s, 10s, 20s
                    print(f"   [!] {modello} occupato (tentativo {tentativo+1}/3). Attendo {attesa}s...")
                    time.sleep(attesa)
                else:
                    print(f"   [!] Errore non recuperabile su {modello}: {e}")
                    break

    print("   [X] Tutti i tentativi falliti: l'articolo verrà ripescato al prossimo giro.")
    return None


def esegui_aggiornamento(conn, filtro_feed=None):
    oggi_str = datetime.now().strftime("%Y-%m-%d")
    mappa_pesi = get_mappa_pesi(conn)
    max_n = CONFIG["max_articoli_per_feed"]
    n_serendipita = CONFIG.get("serendipita_per_categoria", 1)

    for cat in CONFIG["categorie"]:
        feeds_attivi = [f for f in cat["feeds"] if not filtro_feed or filtro_feed.lower() in f.lower()]
        if not feeds_attivi:
            continue

        print(f"\n=== CATEGORIA: {cat['nome']} ===")
        pool_serendipita = []

        for feed_url in feeds_attivi:
            print(f"Scansione completa feed: {feed_url}")
            try:
                feed = feedparser.parse(feed_url)
                entries = espandi_entries(feed_url, feed.entries)

                candidati_feed = []
                for entry in entries:
                    link = entry.get("link", "").strip()
                    if not link or url_gia_processato(conn, link):
                        continue

                    score_loc = calcola_score_locale(entry, cat["keywords"], mappa_pesi)
                    candidati_feed.append((score_loc, entry))

                candidati_feed.sort(key=lambda x: x[0], reverse=True)

                con_match = [x for x in candidati_feed if x[0] > 0]
                senza_match = [x for x in candidati_feed if x[0] == 0]

                top_n = con_match[:max_n]
                esclusi_score = con_match[max_n:] + senza_match

                for sc, ent in esclusi_score:
                    link = ent.get("link", "").strip()
                    titolo = ent.get("title", "Senza titolo").replace("\n", " ").strip()
                    fonte = urlparse(link).netloc.replace("www.", "")
                    salva_articolo(conn, {
                        "url": link, "titolo": titolo, "categoria_id": cat["id"],
                        "categoria_nome": cat["nome"], "fonte": fonte,
                        "data_processamento": oggi_str, "stato": "SCARTATO_SCORE",
                        "score_locale": sc, "ai_score": 0, "ranking_finale": sc,
                        "tags": [], "is_serendipity": 0,
                        "sintesi": f"Non rientrato nei Top {max_n} del feed (Score affinità: {sc})."
                    })

                pool_serendipita.extend(senza_match)

                for sc, ent in top_n:
                    processa_singolo_con_ai(conn, ent, cat, sc, is_serendipity=0, oggi_str=oggi_str, mappa_pesi=mappa_pesi)

            except Exception as e:
                print(f"   [!] Errore sul feed {feed_url}: {e}")

        if pool_serendipita and n_serendipita > 0:
            scelti_serendipita = random.sample(pool_serendipita, min(n_serendipita, len(pool_serendipita)))
            for sc, ent in scelti_serendipita:
                print(" -> [SERENDIPITÀ] Valuto articolo fuori bolla...")
                processa_singolo_con_ai(conn, ent, cat, sc, is_serendipity=1, oggi_str=oggi_str, mappa_pesi=mappa_pesi)

def processa_singolo_con_ai(conn, ent, cat, score_loc, is_serendipity, oggi_str, mappa_pesi):
    link = ent.get("link", "").strip()
    titolo = ent.get("title", "Senza titolo").replace("\n", " ").strip()
    fonte = urlparse(link).netloc.replace("www.", "")

    print(f" -> Analisi AI (Score {score_loc}): {titolo[:55]}...")
    testo = estrai_testo_completo(ent)
    prompt_key = "serendipita" if is_serendipity else cat["prompt_key"]
    res = valuta_con_ai(testo, prompt_key)

    if res:
        stato = "APPROVATO" if res.get("esito", "").upper() == "APPROVATO" else "SCARTATO_AI"
        ai_sc = res.get("ai_score", 0)
        tags = res.get("tags", [])
        molt_fonte = mappa_pesi["fonte"].get(fonte.lower(), 1.0)
        ranking_fin = round((score_loc * molt_fonte) + ai_sc + (2.0 if is_serendipity and stato == "APPROVATO" else 0.0), 2)

        salva_articolo(conn, {
            "url": link, "titolo": titolo, "categoria_id": cat["id"],
            "categoria_nome": cat["nome"], "fonte": fonte,
            "data_processamento": oggi_str, "stato": stato,
            "score_locale": score_loc, "ai_score": ai_sc,
            "ranking_finale": ranking_fin, "tags": tags,
            "is_serendipity": is_serendipity, "sintesi": res.get("sintesi", "")
        })
        print(f"    [{'OK' if stato == 'APPROVATO' else 'X'}] {stato} (AI Score: {ai_sc}/10 | Rank: {ranking_fin})")

def genera_report_html(conn):
    oggi_str = datetime.now().strftime("%Y-%m-%d")
    c = conn.cursor()
    c.execute("""
        SELECT url, titolo, categoria_id, categoria_nome, fonte, data_processamento, 
               stato, score_locale, ai_score, ranking_finale, tags, is_serendipity, sintesi 
        FROM articoli 
        ORDER BY data_processamento DESC, ranking_finale DESC
    """)
    tutti_record = c.fetchall()

    articoli_json = json.dumps([
        {
            "url": r[0], "titolo": r[1], "cat_id": r[2], "cat_nome": r[3],
            "fonte": r[4], "data": r[5], "stato": r[6], "score_loc": r[7],
            "ai_score": r[8], "rank": r[9], "tags": json.loads(r[10] or "[]"),
            "serendipity": bool(r[11]), "sintesi": r[12]
        }
        for r in tutti_record
    ], ensure_ascii=False)

    with open("template.html", "r", encoding="utf-8") as f:
        template = f.read()

    html_finale = (
        template
        .replace("<!--OGGI-->", oggi_str)
        .replace("<!--GITHUB_REPO-->", CONFIG.get("github_repo", ""))
        .replace("/*DATA_JSON*/[]", articoli_json)
    )

    with open("report.html", "w", encoding="utf-8") as f:
        f.write(html_finale)
    print("\nReport navigabile generato con successo in 'report.html'!")

if __name__ == "__main__":
    filtro = sys.argv[1] if len(sys.argv) > 1 else None
    db_conn = init_db()
    sincronizza_feedback_github(db_conn)
    esegui_aggiornamento(db_conn, filtro_feed=filtro)
    genera_report_html(db_conn)
    db_conn.close()


