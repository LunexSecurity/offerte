"""
Bot offerte: Subito + Vinted + eBay  ->  Telegram
Versione per GitHub Actions: fa UN controllo e si chiude.
GitHub lo riavvia da solo ogni 10 minuti (vedi .github/workflows/bot.yml).

Secrets da impostare su GitHub:
  TELEGRAM_TOKEN                            (obbligatorio)
  TELEGRAM_CHAT_ID                          (facoltativo: lo trova da solo)
  EBAY_CLIENT_ID, EBAY_CLIENT_SECRET        (facoltativi: senza, eBay viene saltato)
"""

import base64
import json
import os
import random
import re
import time
from pathlib import Path
from urllib.parse import quote_plus

import requests

# ================== CONFIGURAZIONE ==================

# Siti su cui cercare (metti False per spegnerne uno)
SITI_ATTIVI = {"subito": True, "vinted": True, "ebay": True}

# Ogni ricerca: testo + prezzo massimo che sei disposto a pagare.
# "escludi" = parole che scartano l'annuncio se sono nel titolo.
# "siti" (facoltativo) = cerca solo su questi siti, es. ["subito", "ebay"]
RICERCHE = [
    # --- Guasti / ricambi (si riparano e si rivendono) ---
    {"cerca": "iphone guasto",        "max": 120},
    {"cerca": "iphone schermo rotto", "max": 150},
    {"cerca": "ipad guasto",          "max": 80},
    {"cerca": "macbook guasto",       "max": 200},
    {"cerca": "scheda video guasta",  "max": 80},
    {"cerca": "ps5 guasta",           "max": 150},

    # --- Lotti e svuota casa ---
    {"cerca": "lotto cellulari",      "max": 100},
    {"cerca": "lotto elettronica",    "max": 100},
    {"cerca": "svuoto casa pc",       "max": 100, "siti": ["subito"]},

    # --- Titoli scritti male (chi non sa cosa vende) ---
    {"cerca": "telefono apple",       "max": 150, "escludi": ["pellicola"]},
    {"cerca": "computer portatile apple", "max": 250},
    {"cerca": "scheda grafica",       "max": 120},
]

# Parole che scartano sempre
ESCLUDI_SEMPRE = ["cerco", "compro", "acquisto", "cover", "custodia", "scambio"]

# ====================================================

TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
EBAY_CLIENT_ID = os.environ.get("EBAY_CLIENT_ID", "")
EBAY_CLIENT_SECRET = os.environ.get("EBAY_CLIENT_SECRET", "")

FILE_VISTI = Path("annunci_visti.json")
FILE_CHAT = Path("chat_id.txt")


def trova_chat_id():
    """Se il chat id non è nei Secrets, lo ricava dall'ultimo messaggio scritto al bot."""
    if TELEGRAM_CHAT_ID:
        return TELEGRAM_CHAT_ID
    if FILE_CHAT.exists() and FILE_CHAT.read_text().strip():
        return FILE_CHAT.read_text().strip()
    r = requests.get(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getUpdates", timeout=15)
    for u in reversed(r.json().get("result", [])):
        chat = (u.get("message") or {}).get("chat") or {}
        if chat.get("id"):
            FILE_CHAT.write_text(str(chat["id"]))
            return str(chat["id"])
    raise SystemExit("Scrivi un messaggio al tuo bot su Telegram e rilancia.")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "it-IT,it;q=0.9",
}

ICONE = {"subito": "🟠 Subito", "vinted": "🟢 Vinted", "ebay": "🔵 eBay"}


# ---------- utilità ----------

def carica_visti():
    if FILE_VISTI.exists():
        return set(json.loads(FILE_VISTI.read_text()))
    return set()


def salva_visti(visti):
    FILE_VISTI.write_text(json.dumps(list(visti)[-15000:]))


def a_numero(valore):
    """'1.234,50 €' / '120.0' / 120 -> 120 (euro interi)."""
    if valore is None:
        return None
    if isinstance(valore, (int, float)):
        return int(valore)
    s = str(valore).replace("€", "").strip()
    if "," in s:                       # formato italiano 1.234,50
        s = s.replace(".", "").replace(",", ".")
    m = re.search(r"\d+(\.\d+)?", s)
    return int(float(m.group())) if m else None


def manda_telegram(testo):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    try:
        requests.post(url, data={"chat_id": TELEGRAM_CHAT_ID, "text": testo}, timeout=15)
    except requests.RequestException as e:
        print(f"  ! Errore Telegram: {e}")


# Ogni funzione "cerca_su_X" restituisce una lista di dizionari:
# {"id", "titolo", "prezzo", "link", "dove"}

# ---------- SUBITO ----------

def _trova_annunci_subito(obj):
    trovati = []
    if isinstance(obj, dict):
        if "subject" in obj and "urls" in obj:
            trovati.append(obj)
        else:
            for v in obj.values():
                trovati.extend(_trova_annunci_subito(v))
    elif isinstance(obj, list):
        for v in obj:
            trovati.extend(_trova_annunci_subito(v))
    return trovati


def _prezzo_subito(o):
    if isinstance(o, dict):
        if "/price" in o:
            try:
                return o["/price"]["values"][0]["key"]
            except (KeyError, IndexError, TypeError):
                pass
        for v in o.values():
            r = _prezzo_subito(v)
            if r is not None:
                return r
    elif isinstance(o, list):
        for v in o:
            r = _prezzo_subito(v)
            if r is not None:
                return r
    return None


def cerca_su_subito(testo, massimo):
    url = f"https://www.subito.it/annunci-italia/vendita/usato/?q={quote_plus(testo)}"
    r = requests.get(url, headers=HEADERS, timeout=20)
    r.raise_for_status()
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', r.text, re.S)
    if not m:
        raise RuntimeError("dati non trovati nella pagina (struttura cambiata?)")
    risultati = []
    for a in _trova_annunci_subito(json.loads(m.group(1))):
        link = (a.get("urls") or {}).get("default")
        if not link:
            continue
        geo = a.get("geo") or {}
        dove = ""
        for k in ("town", "city", "province"):
            v = geo.get(k)
            if isinstance(v, dict) and v.get("value"):
                dove = v["value"]
                break
        risultati.append({"id": link, "titolo": a.get("subject", ""),
                          "prezzo": a_numero(_prezzo_subito(a)), "link": link, "dove": dove})
    return risultati


# ---------- VINTED ----------

_vinted = None


def _sessione_vinted():
    """Vinted vuole un cookie: lo prende aprendo la home una volta."""
    global _vinted
    if _vinted is None:
        _vinted = requests.Session()
        _vinted.headers.update(HEADERS)
        _vinted.get("https://www.vinted.it/", timeout=20)
    return _vinted


def cerca_su_vinted(testo, massimo):
    s = _sessione_vinted()
    url = ("https://www.vinted.it/api/v2/catalog/items"
           f"?search_text={quote_plus(testo)}&order=newest_first&price_to={massimo}&per_page=50")
    r = s.get(url, headers={"Accept": "application/json"}, timeout=20)
    r.raise_for_status()
    risultati = []
    for a in r.json().get("items", []):
        prezzo = a.get("price")
        if isinstance(prezzo, dict):
            prezzo = prezzo.get("amount")
        link = a.get("url") or f"https://www.vinted.it/items/{a.get('id')}"
        risultati.append({"id": f"vinted:{a.get('id')}", "titolo": a.get("title", ""),
                          "prezzo": a_numero(prezzo), "link": link, "dove": ""})
    return risultati


# ---------- EBAY (API ufficiale) ----------

_ebay_token = None


def _token_ebay():
    global _ebay_token
    if _ebay_token is None:
        cred = base64.b64encode(f"{EBAY_CLIENT_ID}:{EBAY_CLIENT_SECRET}".encode()).decode()
        r = requests.post("https://api.ebay.com/identity/v1/oauth2/token",
                          headers={"Authorization": f"Basic {cred}",
                                   "Content-Type": "application/x-www-form-urlencoded"},
                          data={"grant_type": "client_credentials",
                                "scope": "https://api.ebay.com/oauth/api_scope"},
                          timeout=20)
        r.raise_for_status()
        _ebay_token = r.json()["access_token"]
    return _ebay_token


def cerca_su_ebay(testo, massimo):
    r = requests.get(
        "https://api.ebay.com/buy/browse/v1/item_summary/search",
        headers={"Authorization": f"Bearer {_token_ebay()}",
                 "X-EBAY-C-MARKETPLACE-ID": "EBAY_IT"},
        params={"q": testo, "sort": "newlyListed", "limit": 50,
                "filter": f"price:[..{massimo}],priceCurrency:EUR,itemLocationCountry:IT"},
        timeout=20)
    r.raise_for_status()
    risultati = []
    for a in r.json().get("itemSummaries", []):
        tipo = " (asta)" if "AUCTION" in (a.get("buyingOptions") or []) else ""
        loc = a.get("itemLocation") or {}
        risultati.append({"id": f"ebay:{a.get('itemId')}", "titolo": a.get("title", "") + tipo,
                          "prezzo": a_numero((a.get("price") or {}).get("value")),
                          "link": a.get("itemWebUrl", ""), "dove": loc.get("city", "")})
    return risultati


CERCATORI = {"subito": cerca_su_subito, "vinted": cerca_su_vinted, "ebay": cerca_su_ebay}


# ---------- giro di controllo ----------

def controlla(visti, primo_giro):
    siti = [s for s, attivo in SITI_ATTIVI.items() if attivo]
    if "ebay" in siti and not (EBAY_CLIENT_ID and EBAY_CLIENT_SECRET):
        siti.remove("ebay")
        print("  (eBay saltato: mancano EBAY_CLIENT_ID / EBAY_CLIENT_SECRET)")

    siti_ko = set()
    for ricerca in RICERCHE:
        testo, massimo = ricerca["cerca"], ricerca["max"]
        escludi = [p.lower() for p in ricerca.get("escludi", []) + ESCLUDI_SEMPRE]

        for sito in ricerca.get("siti", siti):
            if sito not in siti or sito in siti_ko:
                continue
            try:
                annunci = CERCATORI[sito](testo, massimo)
            except Exception as e:  # un sito che non va non blocca gli altri
                print(f"  ! {sito} non risponde ({e}) — lo salto per questo giro")
                siti_ko.add(sito)
                continue

            nuovi = 0
            for a in annunci:
                if a["id"] in visti:
                    continue
                visti.add(a["id"])
                if any(p in a["titolo"].lower() for p in escludi):
                    continue
                if not a["prezzo"] or a["prezzo"] > massimo:
                    continue
                nuovi += 1
                if not primo_giro:
                    dove = f"  📍 {a['dove']}" if a["dove"] else ""
                    manda_telegram(f"{ICONE[sito]}\n🔥 {a['titolo']}\n💶 {a['prezzo']} €{dove}\n"
                                   f"🔎 {testo} (max {massimo} €)\n{a['link']}")
            print(f"  [{sito}] {testo}: {len(annunci)} letti, {nuovi} nuovi in prezzo")
            time.sleep(random.uniform(2, 4))


def main():
    global TELEGRAM_CHAT_ID
    TELEGRAM_CHAT_ID = trova_chat_id()
    visti = carica_visti()
    primo_giro = len(visti) == 0
    if primo_giro:
        manda_telegram("✅ Bot avviato. Memorizzo gli annunci attuali, da ora ti avviso solo dei nuovi.")
    print(time.strftime("[%H:%M] Controllo..."))
    controlla(visti, primo_giro)
    salva_visti(visti)


if __name__ == "__main__":
    main()
