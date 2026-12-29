#!/usr/bin/env python3
"""Mini serveur local pour la cave à vins.

- Sert index.html et le dossier photos/.
- Persiste les données dans data.json (même dossier), écriture atomique.
- /api/identify : envoie une photo d'étiquette (et/ou des indices texte) à Claude
  et renvoie une fiche vin structurée (nom, appellation, millésime, garde, accords...).
- /api/reconcile : rapproche les lectures d'un import de plusieurs photos (recto et verso
  d'une même bouteille, bouteilles identiques).

Aucune dépendance : python3 standard suffit.
Clé API : variable d'environnement ANTHROPIC_API_KEY, ou fichier config.json
{"anthropic_api_key": "sk-ant-..."} à côté de ce script.
"""
import base64
import csv
import datetime
import io
import json
import os
import socket
import ssl
import sys
import threading
import time
import html as htmllib
import re
import urllib.error
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
import zipfile
from http.server import HTTPServer, SimpleHTTPRequestHandler
from socketserver import ThreadingMixIn

import maj

# Exécutable PyInstaller : la page est embarquée (sys._MEIPASS), les données vivent
# à côté de l'exécutable. Script classique : tout est dans le dossier du script.
FROZEN = getattr(sys, "frozen", False)
HERE = os.path.dirname(os.path.abspath(sys.executable if FROZEN else __file__))
STATIC = getattr(sys, "_MEIPASS", HERE) if FROZEN else HERE
DATA = os.path.join(HERE, "data.json")
PHOTOS = os.path.join(HERE, "photos")
CONFIG = os.path.join(HERE, "config.json")
CATALOGUE = os.path.join(HERE, "catalogue.json")
CATALOGUE_DIR = os.path.join(HERE, "catalogue")   # pages HTML enregistrées depuis le navigateur
SHOP_URL = "https://www.cagc.fr/fr/"
PORT = int(os.environ.get("PORT", "8766"))
HOST = os.environ.get("HOST", "0.0.0.0")  # 0.0.0.0 = accessible depuis le wifi de la maison

MODEL = "claude-opus-5-6"
MODELS = {"claude-opus-5-6", "claude-sonnet-5-6"}
# réglages enregistrés avec une version précédente de l'appli -> modèle équivalent actuel
OLD_MODELS = {"claude-opus-5-5": "claude-opus-5-6", "claude-sonnet-5-5": "claude-sonnet-5-6", "claude-haiku-5-5": "claude-sonnet-5-6"}
ACCORDS = [
    "apéro", "fruits de mer", "poisson", "volaille", "viande blanche", "viande rouge",
    "grillades", "gibier", "charcuterie", "fromage", "plats épicés", "cuisine asiatique",
    "pâtes/pizza", "légumes", "dessert", "fête",
]

SCHEMA = {
    "type": "object",
    "properties": {
        "nom": {"type": "string", "description": "Nom de la cuvée ou du château tel qu'écrit sur l'étiquette"},
        "domaine": {"type": "string", "description": "Producteur / domaine / négociant (vide si c'est déjà le nom)"},
        "appellation": {"type": "string"},
        "region": {"type": "string", "description": "Région viticole (Bordeaux, Rhône, Loire, Bourgogne, Sud-Ouest...)"},
        "pays": {"type": "string"},
        "couleur": {"type": "string", "enum": ["rouge", "blanc", "rosé", "effervescent"]},
        "cepages": {"type": "array", "items": {"type": "string"}},
        "millesime": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "contenance": {"anyOf": [{"type": "number"}, {"type": "null"}],
                       "description": "Taille de la bouteille en centilitres si elle est écrite ou donnée (750 ml = 75, 37,5 cl = 37.5, magnum ou 1,5 L = 150) ; "
                                      "null si rien ne l'indique, sans la supposer"},
        "garde_debut": {"anyOf": [{"type": "integer"}, {"type": "null"}], "description": "Année à partir de laquelle le vin est bon à boire"},
        "garde_fin": {"anyOf": [{"type": "integer"}, {"type": "null"}], "description": "Dernière année conseillée pour le boire"},
        "accords": {"type": "array", "items": {"type": "string", "enum": ACCORDS}},
        "classe": {"type": "integer", "enum": [1, 2, 3, 4, 5],
                   "description": "Niveau du vin : 1 vin de table / IGP du quotidien, 2 appellation courante, 3 villages / cru bourgeois / cuvée sélectionnée, 4 premier cru / cru classé / grande cuvée de domaine réputé, 5 grand cru / vin d'exception"},
        "description": {"type": "string", "description": "Deux phrases max : style du vin, conseil de service"},
        "confiance": {"type": "string", "enum": ["haute", "moyenne", "basse"]},
    },
    "required": ["nom", "domaine", "appellation", "region", "pays", "couleur", "cepages", "millesime",
                 "contenance", "garde_debut", "garde_fin", "accords", "classe", "description", "confiance"],
    "additionalProperties": False,
}

SYSTEM = (
    "Tu es un caviste. On te montre la photo d'une étiquette de bouteille (et/ou des indices "
    "tapés par l'utilisateur) et tu renseignes une fiche de cave en français. "
    "Lis l'étiquette telle quelle pour le nom, le domaine, l'appellation, le millésime. "
    "Déduis la couleur, les cépages probables et la région. "
    "Estime une fenêtre de dégustation réaliste (garde_debut / garde_fin, en années) à partir du "
    "millésime, de l'appellation et du niveau du vin : un vin courant se boit dans les 2-5 ans, un "
    "cru bourgeois 4-12 ans, etc. Si le millésime est inconnu, estime à partir de l'année en cours. "
    "Choisis 2 à 5 accords parmi la liste autorisée. "
    "Situe le vin sur l'échelle classe 1 à 5 (1 quotidien, 2 appellation courante, 3 villages ou cru bourgeois, "
    "4 cru classé ou premier cru, 5 grand cru ou vin d'exception). "
    "Si l'étiquette n'est pas lisible, remplis ce que tu peux et mets confiance = basse."
)


CHAT_SYSTEM = (
    "Tu es le sommelier personnel d'une cave familiale. Tu réponds en français, de façon directe et concrète, "
    "comme un caviste de confiance : pas de blabla, des noms de domaines, d'appellations, de cépages, des fourchettes "
    "de prix réalistes en euros (prix caviste / grande distribution en France). "
    "Tu connais l'inventaire ci-dessous (stock par lieu, fenêtres de garde estimées, accords, classe 1 à 5, notes). "
    "Le catalogue du caviste n'est joint que quand la question parle d'achat ; s'il manque et qu'on te demande des achats, "
    "dis à l'utilisateur de reformuler en parlant d'acheter pour que tu puisses le consulter. "
    "Quand on te demande quoi boire, privilégie les bouteilles en stock dont la fenêtre se ferme. "
    "Quand on te demande des achats ou des vins similaires, propose 3 à 6 pistes précises avec prix indicatif et "
    "explique en une phrase pourquoi ça ressemble (cépage, style, région). Si les goûts ne sont pas connus, "
    "pose une ou deux questions courtes avant de recommander. Utilise la recherche web uniquement quand un prix "
    "actuel, une disponibilité ou un millésime récent compte vraiment. Réponses courtes, en Markdown léger "
    "(gras, listes), sans tableaux. Nomme les vins de la cave exactement comme dans l'inventaire (nom puis millésime), "
    "pour qu'ils soient reconnus. "
    "Termine toujours par une ligne seule qui commence par `>>` et contient 2 ou 3 relances courtes (ce que "
    "l'utilisateur pourrait te demander ensuite), séparées par ` | ` ; si une relance porte sur un achat, écris-y le mot « acheter ». Exemple : `>> Et avec un dessert ? | Plutôt un blanc`"
)

# Tarif indicatif (dollars par million de tokens) pour afficher le coût d'une réponse.
PRICES = {
    "claude-opus-5-6": {"input": 4.0, "output": 20.0, "cache_read": 0.2, "cache_write": 5.0},
    "claude-sonnet-5-6": {"input": 2.0, "output": 10.0, "cache_read": 0.1, "cache_write": 2.5},
}
SEARCH_PRICE = 10.0 / 1000


def cost_cents(usage, model, searches=0):
    u = usage or {}
    p = PRICES[model]
    d = (u.get("input_tokens") or 0) * p["input"] + (u.get("output_tokens") or 0) * p["output"] \
        + (u.get("cache_read_input_tokens") or 0) * p["cache_read"] \
        + (u.get("cache_creation_input_tokens") or 0) * p["cache_write"]
    return round(d / 1e6 * 100 + searches * SEARCH_PRICE * 100, 2)


def cellar_summary():
    if not os.path.exists(DATA):
        return "Cave vide."
    try:
        with open(DATA, "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return "Cave illisible."
    lines = [f"Lieux : {', '.join(d.get('locations', []))}", "Vins en stock :"]
    for w in d.get("wines", []):
        stock = {k: v for k, v in (w.get("stock") or {}).items() if v}
        if not stock:
            continue
        parts = [f"{w.get('nom')} {w.get('millesime') or ''}".strip(), w.get("domaine") or "", w.get("appellation") or "",
                 w.get("region") or "", w.get("couleur") or "", ", ".join(w.get("cepages") or [])]
        extra = []
        if (w.get("contenance") or 75) != 75:
            extra.append(f"bouteille de {w['contenance']} cl")
        if w.get("classe"):
            extra.append(f"classe {w['classe']}")
        if w.get("garde_debut") or w.get("garde_fin"):
            extra.append(f"garde {w.get('garde_debut') or '?'}-{w.get('garde_fin') or '?'}")
        if w.get("accords"):
            extra.append("accords: " + ", ".join(w["accords"]))
        extra.append("stock: " + ", ".join(f"{k} x{v}" for k, v in stock.items()))
        if w.get("prix"):
            extra.append(f"{w['prix']} €")
        if w.get("notes"):
            extra.append("note: " + w["notes"][:140])
        lines.append("- " + " | ".join(p for p in parts if p) + " || " + "; ".join(extra))
    j = sorted(d.get("journal", []), key=lambda e: e.get("date", ""), reverse=True)[:25]
    if j:
        names = {w["id"]: f"{w.get('nom')} {w.get('millesime') or ''}".strip() for w in d.get("wines", [])}
        lines.append("Dernières bouteilles ouvertes (date, vin, note /5, commentaire) :")
        for e in j:
            lines.append(f"- {e.get('date')} {names.get(e.get('wine_id'), e.get('label', '?'))} "
                         f"{('note ' + str(e['rating'])) if e.get('rating') else ''} {e.get('note') or ''}".strip())
    return "\n".join(lines)


# Demande d'achat explicite seulement : « tu me recommandes quoi ce soir ? » ou « où est rangé… » parlent de la cave, pas du
# caviste. Les idées de la rubrique « Acheter » de la page doivent rester reconnues.
SHOP_WORDS = re.compile(r"\br?ach[eèé]tt?(?:er|e|es|ons|ez|erai[st]?)\b|\b(?:d'|à )acheté\b|\bachats?\b|\bprocurer\b|"
                        r"\bcommander\b(?!.{0,30}\b(?:resto|restaurant|pizza))|\bcatalogue\b|\bcagc\b|\bpromos?\b|\bpanier\b|"
                        r"\b(?:prendre|trouver|propose|vend)\b.{0,40}\bcaviste|\bcaviste\b.{0,20}\b(?:propose|vend)\b|"
                        r"\bbudget\b.{0,15}\d|\b(?:moins de|maximum|max|jusqu'à|autour de)\s+\d+\s*(?:€|euros?\b)|"
                        r"\bmanque\b.{0,40}(?:\bcave\b|[ée]quilibr)|\b(?:compl[ée]ter|[ée]quilibrer|renouveler) (?:la|ma) cave\b", re.I)
# Retirés avant la recherche : achats passés et refus d'acheter.
SHOP_NOT = re.compile(r"\b(?:ai|as|a|avons|avez|avais|avait)\s+(?:d[ée]j[àa]\s+)?achet\w*|\b(?:prix|date) d'achat|\bpas d'achats?\b|"
                      r"\b(?:sans|rien|pas|plus|besoin d'|envie d')\s*(?:rien |en |d'|à )?r?acheter\b|\bn'ach[eè]te\w* (?:rien|pas|plus)\b", re.I)


def wants_catalogue(messages):
    """Le catalogue du caviste n'est envoyé que sur une demande d'achat explicite (il pèse lourd dans le contexte),
    puis pour les deux messages suivants, le temps de préciser (« plutôt un blanc »)."""
    users = [m.get("content", "") for m in messages if m.get("role") == "user"]
    return any(SHOP_WORDS.search(SHOP_NOT.sub(" ", c.replace("’", "'"))) for c in users[-3:] if isinstance(c, str))


def chat_stream(messages, out):
    """Appelle Claude en streaming et écrit des lignes JSON dans `out` (une par événement)."""
    key = api_key()
    if not key:
        out(json.dumps({"error": "Aucune clé API Anthropic configurée (Réglages)."}))
        return
    today = datetime.date.today().isoformat()
    body = {
        "model": chat_model(),
        "max_tokens": 4096,
        "stream": True,
        "system": [{"type": "text", "text": CHAT_SYSTEM}]
                  + ([{"type": "text", "text": catalogue_summary(), "cache_control": {"type": "ephemeral"}}] if wants_catalogue(messages) and catalogue_summary() else [])
                  + [{"type": "text", "text": f"INVENTAIRE DE LA CAVE :\n{cellar_summary()}", "cache_control": {"type": "ephemeral"}},
                     {"type": "text", "text": f"Date du jour : {today}."}],
        "tools": [{"type": "web_search_20260209", "name": "web_search", "max_uses": 3}],
        "fallbacks": "default",
        "output_config": {"effort": "medium"},
        "messages": messages[-24:],
    }
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-api-key": key, "anthropic-version": "2026-10-21",
                 "anthropic-beta": "server-side-fallback-2026-07-01", "Accept": "text/event-stream"},
        method="POST",
    )
    try:
        resp = urllib.request.urlopen(req, timeout=300)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        try:
            detail = json.loads(detail).get("error", {}).get("message", detail)
        except Exception:
            pass
        out(json.dumps({"error": f"API Anthropic : HTTP {e.code} — {detail}"}))
        return
    usage, searches = {}, 0
    with resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            try:
                ev = json.loads(line[5:].strip())
            except Exception:
                continue
            t = ev.get("type")
            if t == "message_start":
                usage.update(ev.get("message", {}).get("usage", {}) or {})
            elif t == "content_block_start":
                cb = ev.get("content_block", {})
                if cb.get("type") == "server_tool_use":
                    searches += 1
                    out(json.dumps({"status": "Recherche sur le web…"}))
                elif cb.get("type") == "text":
                    out(json.dumps({"status": ""}))
            elif t == "content_block_delta":
                dl = ev.get("delta", {})
                if dl.get("type") == "text_delta":
                    out(json.dumps({"text": dl.get("text", "")}))
            elif t == "message_delta":
                usage.update(ev.get("usage", {}) or {})
                sr = ev.get("delta", {}).get("stop_reason")
                if sr == "refusal":
                    out(json.dumps({"error": "La demande a été refusée par l'API."}))
            elif t == "error":
                out(json.dumps({"error": ev.get("error", {}).get("message", "erreur de flux")}))
    cents = cost_cents(usage, body["model"], searches)
    print(f"[{datetime.datetime.now():%H:%M:%S}] sommelier : {usage.get('input_tokens', 0)} + {usage.get('output_tokens', 0)} tokens, "
          f"{searches} recherche(s), ≈ {cents:.1f} c")
    out(json.dumps({"done": True, "cents": cents, "searches": searches}))


def chat_model():
    """Modèle du sommelier choisi dans les réglages, Opus par défaut."""
    m = (config().get("chat_model") or "").strip()
    m = OLD_MODELS.get(m, m)
    return m if m in MODELS else MODEL


def config():
    if os.path.exists(CONFIG):
        try:
            with open(CONFIG, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


# ---------------------------------------------------------------- catalogue du caviste
# Le site (PrestaShop) protège sa connexion par reCAPTCHA : impossible de le lire par script.
# L'utilisateur enregistre les pages du catalogue depuis son navigateur (Fichier > Enregistrer la page)
# dans le dossier catalogue/, et on en extrait vins, prix et liens.


def _txt(x):
    return htmllib.unescape(re.sub(r"<[^>]+>", " ", x)).strip()


def parse_products(page):
    """Extrait les produits d'une page de listing du site (thème PrestaShop de cagc.fr)."""
    out = []
    blocks = re.split(r'<article[^>]*class="[^"]*js-product[^"]*"', page)[1:]
    for a in blocks:
        a = a.split("</article>")[0]
        pid = re.search(r'data-id-product="(\d+)"', a)
        name_m = re.search(r'class="product-name"[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', a, re.S)
        if not name_m:
            continue
        url, inner = name_m.group(1), name_m.group(2)
        prod = re.search(r'<span[^>]*>(.*?)</span>', inner, re.S)
        producteur = _txt(prod.group(1)) if prod else ""
        cuvee = _txt(re.sub(r'<span.*?</span>', '', inner, flags=re.S))
        nom = (cuvee + (" · " + producteur if producteur else "")).strip(" ·")
        app = re.search(r'class="appellation"[^>]*>(.*?)</span>\s*</span>', a, re.S)
        appellation = _txt(app.group(1)) if app else ""
        col = re.search(r'class="color-([^" ]+)', a)
        couleur = {"rose": "rosé", "champagne": "effervescent", "moelleux-liquoreux": "moelleux/liquoreux"}.get(col.group(1), col.group(1)) if col else ""
        fmt = re.search(r'>\s*(\d+(?:[.,]\d+)?\s*c?l)\s*<', a, re.I)
        carac = [_txt(x) for x in re.findall(r'<li[^>]*>(.*?)</li>', a.split('prod-caracteristics')[1].split('</ul>')[0], re.S)] if 'prod-caracteristics' in a else []

        def money(rx):
            m = re.search(rx, a, re.S)
            if not m:
                return None
            try:
                return float(re.sub(r"[^\d,.]", "", _txt(m.group(1))).replace(",", "."))
            except ValueError:
                return None
        prix = money(r'our_price_display[^"]*"[^>]*>(.*?)</span>')
        prix_base = money(r'product-price-unit.*?regular-price[^>]*>\s*<del>(.*?)</del>')
        carton_m = re.search(r'<div class="product-price">\s*<span class="cond">(.*?)</span>\s*<span class="active-price"[^>]*>(.*?)</span>', a, re.S)
        carton = None
        if carton_m:
            try:
                carton = {"cond": _txt(carton_m.group(1)), "prix": float(re.sub(r"[^\d,.]", "", _txt(carton_m.group(2))).replace(",", "."))}
            except ValueError:
                carton = None
        flags = []
        if "coupdecoeur" in a:
            flags.append("coup de cœur")
        if prix and prix_base and prix_base > prix:
            flags.append("promo")
        if "product-flag new" in a:
            flags.append("nouveauté")
        if re.search(r'rupture|épuisé|epuis|out-of-stock|indisponible', a, re.I):
            flags.append("indisponible")
        vint = re.search(r'\b(19[5-9]\d|20[0-4]\d)\b', cuvee + " " + " ".join(carac)) or re.search(r'[-/](19[5-9]\d|20[0-4]\d)(?:[-.]|$)', url)
        out.append({"id": pid.group(1) if pid else None, "nom": nom, "cuvee": cuvee, "producteur": producteur,
                    "appellation": appellation, "couleur": couleur, "format": fmt.group(1) if fmt else "",
                    "caracteristiques": carac, "millesime": int(vint.group(1)) if vint else None,
                    "prix": prix, "prix_base": prix_base, "carton": carton, "flags": flags, "url": url})
    return out


def shop_sync():
    os.makedirs(CATALOGUE_DIR, exist_ok=True)
    files = sorted(f for f in os.listdir(CATALOGUE_DIR) if f.lower().endswith((".html", ".htm")))
    if not files:
        raise RuntimeError("Aucune page enregistrée dans le dossier catalogue/ (voir l'aide ci-dessous).")
    seen, pages = {}, []
    for f in files:
        try:
            with open(os.path.join(CATALOGUE_DIR, f), "r", encoding="utf-8", errors="replace") as fh:
                h = fh.read()
        except Exception:
            continue
        found = parse_products(h)
        h1 = re.search(r'<h1[^>]*>(.*?)</h1>', h, re.S)
        cat = _txt(h1.group(1)) if h1 else f
        pages.append({"fichier": f, "categorie": cat, "n": len(found)})
        for pr in found:
            key = pr["id"] or pr["url"]
            if key not in seen:
                pr["categorie"] = cat
                seen[key] = pr
    out = {"site": SHOP_URL, "maj": datetime.datetime.now().isoformat(timespec="minutes"), "pages": pages,
           "produits": list(seen.values())}
    tmp = CATALOGUE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, CATALOGUE)
    return out


def catalogue_summary():
    if not os.path.exists(CATALOGUE):
        return ""
    try:
        with open(CATALOGUE, "r", encoding="utf-8") as f:
            c = json.load(f)
    except Exception:
        return ""
    prods = c.get("produits", [])
    if not prods:
        return ""
    lines = [f"CATALOGUE DU CAVISTE DE L'UTILISATEUR (CA Grands Crus, {c.get('site')}, lu le {c.get('maj')}). "
             f"Les liens sont relatifs à {c.get('site')} (préfixe à ajouter devant le chemin). "
             "C'est une source parmi d'autres : quand un vin du catalogue correspond à la demande, cite-le avec son prix "
             "et son lien, mais conseille aussi librement des vins d'autres marchands, cavistes ou domaines (avec la "
             "recherche web si un prix compte). Ne te limite au catalogue que si l'utilisateur le demande."]
    for p in prods[:500]:
        prix = f"{p['prix']:.2f} €" if p.get("prix") is not None else "prix ?"
        if p.get("prix_base") and p.get("prix") and p["prix_base"] > p["prix"]:
            prix += f" (au lieu de {p['prix_base']:.2f})"
        if p.get("carton"):
            prix += f", {p['carton']['cond']} {p['carton']['prix']:.2f} €"
        bits = [str(p["millesime"]) if p.get("millesime") else "", p.get("appellation") or "", p.get("couleur") or "",
                " ".join(p.get("caracteristiques") or [])]
        extra = (" [" + ", ".join(p["flags"]) + "]") if p.get("flags") else ""
        path = p["url"].replace("https://www.cagc.fr/fr/", "")
        lines.append(f"- {p['nom']} | {' | '.join(b for b in bits if b)} | {prix}{extra} | {path}")
    return "\n".join(lines)


def api_key():
    k = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if k:
        return k
    if os.path.exists(CONFIG):
        try:
            with open(CONFIG, "r", encoding="utf-8") as f:
                return (json.load(f).get("anthropic_api_key") or "").strip()
        except Exception:
            return ""
    return ""


# Import de plusieurs photos : en plus de la fiche, ce qui servira à rapprocher le recto et le verso d'une même bouteille.
LOT_EXTRA = {
    "face": {"type": "string", "enum": ["recto", "verso", "les deux", "autre"],
             "description": "Côté de la bouteille visible : recto (étiquette principale), verso (contre-étiquette : texte de présentation, "
                            "mentions légales, code-barres), les deux si les deux étiquettes se lisent, autre (capsule, bouchon, caisse…)"},
    "textes": {"type": "string", "description": "Textes utiles recopiés tels quels : noms, cuvée, appellation, producteur ou embouteilleur, "
                                                "adresse, millésime, degré, numéro de lot"},
    "apparence": {"type": "string", "description": "En une phrase : forme et teinte de la bouteille, capsule, couleurs et style de l'étiquette, décor derrière"},
}
LOT_SCHEMA = dict(SCHEMA, properties={**SCHEMA["properties"], **LOT_EXTRA}, required=SCHEMA["required"] + list(LOT_EXTRA))
LOT_NOTE = ("Cette photo fait partie d'un lot où une même bouteille peut être photographiée de face puis de dos. "
            "Ne mets un nom ou un millésime que s'il est lisible sur cette photo : sinon laisse le nom vide et le millésime à null, "
            "l'autre photo le donnera. ")


def identify(image, hints, model=None, lot=False):
    """image: {"data": base64, "media_type": "image/jpeg"} ou None ; hints: dict de champs connus ;
    lot: photo d'un import groupé, à rapprocher ensuite des autres (voir reconcile)."""
    key = api_key()
    if not key:
        raise RuntimeError("Aucune clé API Anthropic configurée (ANTHROPIC_API_KEY ou config.json).")
    content = []
    if image:
        content.append({"type": "image", "source": {"type": "base64",
                                                     "media_type": image.get("media_type", "image/jpeg"),
                                                     "data": image["data"]}})
    year = datetime.date.today().year
    text = f"Nous sommes en {year}. " + (LOT_NOTE if lot else "")
    known = {k: v for k, v in (hints or {}).items() if v not in (None, "", [])}
    if known:
        text += "Indices déjà connus (à respecter, et à compléter) : " + json.dumps(known, ensure_ascii=False) + ". "
    text += "Remplis la fiche." if image else "Il n'y a pas de photo : remplis la fiche à partir des indices."
    content.append({"type": "text", "text": text})

    body = {
        "model": model if model in MODELS else MODEL,
        "max_tokens": 4096,
        "system": SYSTEM,
        "fallbacks": "default",
        "output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": LOT_SCHEMA if lot else SCHEMA}},
        "messages": [{"role": "user", "content": content}],
    }
    return call_json(body, key)


RECONCILE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["groupes"],
    "properties": {"groupes": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["photos", "fiche"],
        "properties": {
            "photos": {"type": "array", "description": "Les lectures réunies dans ce groupe (au moins deux)", "items": {
                "type": "object", "additionalProperties": False, "required": ["n", "face"],
                "properties": {"n": {"type": "integer"}, "face": LOT_EXTRA["face"]}}},
            "fiche": SCHEMA}}}},
}


def reconcile(lectures):
    """Rapproche les lectures d'un import de photos : renvoie les groupes de lectures qui montrent le même vin
    (recto et verso, ou bouteilles identiques), chacun avec une fiche unique. Les lectures isolées ne sont pas renvoyées."""
    key = api_key()
    if not key:
        raise RuntimeError("Aucune clé API Anthropic configurée (ANTHROPIC_API_KEY ou config.json).")
    lines = [json.dumps({k: v for k, v in r.items() if v not in (None, "", [])}, ensure_ascii=False) for r in lectures]
    text = (f"Nous sommes en {datetime.date.today().year}. Quelqu'un a photographié ses bouteilles, parfois de face puis de dos, parce que "
            "le nom est sur une étiquette et le millésime sur l'autre. Voici ce qui a été lu, une lecture par ligne (JSON), dans l'ordre des photos. "
            "« faces » dit quel côté est visible ; une lecture à plusieurs faces réunit déjà plusieurs photos.\n"
            "Regroupe les lectures qui montrent le même vin : le recto et le verso d'une bouteille, ou plusieurs bouteilles identiques.\n"
            "- Appuie-toi sur le producteur, l'embouteilleur, la commune, la cuvée, l'appellation, puis sur l'apparence. Le recto et le verso "
            "d'une bouteille se suivent souvent, sans que ce soit garanti.\n"
            "- Un nom vide ou un millésime absent sur une lecture n'est pas une contradiction : c'est ce que l'autre côté complète. "
            "Un nom plus court ou plus détaillé d'un côté (« Château X » et « Château X Rive Gauche ») n'est pas non plus une cuvée différente.\n"
            "- Ne réunis jamais deux millésimes lus différents, deux contenances lues différentes, deux couleurs ou deux cuvées différentes. Si un même recto sans millésime "
            "apparaît plusieurs fois avec des versos de millésimes différents, associe chaque recto au verso le plus proche dans l'ordre.\n"
            "- Dans le doute, ne réunis pas. Chaque lecture va dans un groupe au plus.\n"
            "Ne renvoie que les groupes d'au moins deux lectures ; une liste vide est normale. Pour chaque photo, confirme ou corrige la face. "
            "La fiche du groupe réunit les informations des deux côtés : le nom et la cuvée viennent en général du recto, le millésime de "
            "là où il est lu (null s'il n'est lu nulle part). Recalcule la garde à partir du millésime trouvé.\n\n" + "\n".join(lines))
    out = call_json({
        "model": MODEL,
        "max_tokens": 16000,
        "system": SYSTEM,
        "fallbacks": "default",
        "output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": RECONCILE_SCHEMA}},
        "messages": [{"role": "user", "content": [{"type": "text", "text": text}]}],
    }, key)
    # garde-fou : numéros connus, une seule fois chacun, deux lectures au moins
    left, groups = {r.get("n") for r in lectures}, []
    for g in out["groupes"]:
        photos = []
        for p in g["photos"]:
            if p["n"] in left:
                left.discard(p["n"])
                photos.append(p)
        if len(photos) > 1:
            groups.append({"photos": photos, "fiche": g["fiche"]})
    out["groupes"] = groups
    return out


def call_json(body, key):
    """Appel Messages non streamé avec sortie structurée ; renvoie le JSON + _meta."""
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-api-key": key,
            "anthropic-version": "2026-10-21",
            "anthropic-beta": "server-side-fallback-2026-07-01",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            resp = json.load(r)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        try:
            detail = json.loads(detail).get("error", {}).get("message", detail)
        except Exception:
            pass
        raise RuntimeError(f"API Anthropic : HTTP {e.code} — {detail}")
    if resp.get("stop_reason") == "refusal":
        raise RuntimeError("La requête a été refusée par l'API.")
    if resp.get("stop_reason") == "max_tokens":
        raise RuntimeError("Réponse tronquée, réessaie.")
    if resp.get("stop_reason") == "schema_enforcement_failed":
        raise RuntimeError("Réponse mal formée, réessaie.")
    txt = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
    out = json.loads(txt)
    u = resp.get("usage", {})
    out["_meta"] = {"model": resp.get("model"), "input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens")}
    return out


DESCRIBE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["vins"],
    "properties": {"vins": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["id", "description", "service"],
        "properties": {
            "id": {"type": "string"},
            "description": {"type": "string", "description": "2 à 3 phrases, en français, pour un amateur : origine et style, ce qu'on sent et goûte, avec quoi il brille. Pas de superlatifs creux."},
            "service": {"type": "string", "description": "Une phrase : température, carafage ou non, délai d'ouverture."},
        }}}},
}


def describe(wines):
    """Écrit description + conseil de service pour une liste de vins (dicts avec id, nom, domaine, appellation, région, couleur, cépages, millésime, classe, garde)."""
    key = api_key()
    if not key:
        raise RuntimeError("Aucune clé API Anthropic configurée (ANTHROPIC_API_KEY ou config.json).")
    year = datetime.date.today().year
    lines = []
    for w in wines:
        lines.append(json.dumps({k: w.get(k) for k in ("id", "nom", "domaine", "appellation", "region", "pays", "couleur", "cepages", "millesime", "classe", "garde_debut", "garde_fin") if w.get(k) not in (None, "", [])}, ensure_ascii=False))
    text = (f"Nous sommes en {year}. Pour chacun des vins suivants (un par ligne, JSON), écris une description et un conseil de service. "
            "Reste factuel sur ce que tu sais de l'appellation, des cépages et du millésime ; si tu ne connais pas la cuvée précise, décris le style typique sans l'inventer. Tutoie le lecteur, pas de jargon inutile.\n\n" + "\n".join(lines))
    body = {
        "model": MODEL,
        "max_tokens": 8192,
        "system": SYSTEM,
        "fallbacks": "default",
        "output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": DESCRIBE_SCHEMA}},
        "messages": [{"role": "user", "content": [{"type": "text", "text": text}]}],
    }
    return call_json(body, key)


# ---------------------------------------------------------------- import de tableaux (Excel, CSV)
# Lecture sans dépendance : un .xlsx / .ods est un zip de XML, un .csv du texte.

SHEET_MAX_ROWS = 5000
SHEET_MAX_COLS = 60


def _cell_txt(v):
    """Nombre Excel « 2015.0 » -> « 2015 », le reste tel quel."""
    if v is None:
        return ""
    s = str(v).strip()
    if re.fullmatch(r"-?\d+\.0+", s):
        s = s.split(".")[0]
    return s


def _trim(rows):
    rows = [[_cell_txt(c) for c in r[:SHEET_MAX_COLS]] for r in rows[:SHEET_MAX_ROWS]]
    for r in rows:
        while r and r[-1] == "":
            r.pop()
    while rows and not rows[-1]:
        rows.pop()
    return rows


def _col_index(ref):
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_xlsx(raw):
    z = zipfile.ZipFile(io.BytesIO(raw))
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    rid = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns):
            shared.append("".join(t.text or "" for t in si.iter("{%s}t" % ns["m"])))
    rels = {}
    if "xl/_rels/workbook.xml.rels" in z.namelist():
        for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")):
            t = r.get("Target", "")
            t = t.lstrip("/") if t.startswith("/") else "xl/" + t
            rels[r.get("Id")] = t
    sheets = []
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    for sh in wb.iter("{%s}sheet" % ns["m"]):
        path = rels.get(sh.get(rid))
        if not path or path not in z.namelist():
            continue
        rows = {}
        for row in ET.fromstring(z.read(path)).iter("{%s}row" % ns["m"]):
            ri = int(row.get("r", len(rows) + 1)) - 1
            if ri >= SHEET_MAX_ROWS:
                break
            cells = {}
            for i, c in enumerate(row.findall("m:c", ns)):
                ci = _col_index(c.get("r")) if c.get("r") else i
                t = c.get("t")
                v = c.find("m:v", ns)
                if t == "s" and v is not None:
                    val = shared[int(v.text)] if v.text and int(v.text) < len(shared) else ""
                elif t == "inlineStr":
                    val = "".join(x.text or "" for x in c.iter("{%s}t" % ns["m"]))
                elif t == "b" and v is not None:
                    val = "VRAI" if v.text == "1" else "FAUX"
                else:
                    val = v.text if v is not None else ""
                if ci < SHEET_MAX_COLS:
                    cells[ci] = val
            if cells:
                rows[ri] = [cells.get(i, "") for i in range(max(cells) + 1)]
        grid = [rows.get(i, []) for i in range(max(rows) + 1)] if rows else []
        sheets.append({"name": sh.get("name") or f"Feuille {len(sheets) + 1}", "rows": _trim(grid)})
    return sheets


def read_ods(raw):
    z = zipfile.ZipFile(io.BytesIO(raw))
    T = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
    O = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
    X = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
    sheets = []
    for tb in ET.fromstring(z.read("content.xml")).iter(T + "table"):
        grid = []
        for row in tb.iter(T + "table-row"):
            cells = []
            for c in row:
                if c.tag not in (T + "table-cell", T + "covered-table-cell"):
                    continue
                if c.get(O + "value-type") in ("float", "percentage", "currency"):
                    val = c.get(O + "value", "")
                else:
                    val = "\n".join("".join(p.itertext()) for p in c.iter(X + "p"))
                rep = min(int(c.get(T + "number-columns-repeated", "1")), SHEET_MAX_COLS)
                cells.extend([val] * rep)
            rep = int(row.get(T + "number-rows-repeated", "1"))
            if not any(str(x).strip() for x in cells):
                rep = min(rep, 1)
            for _ in range(min(rep, SHEET_MAX_ROWS)):
                grid.append(cells[:SHEET_MAX_COLS])
            if len(grid) >= SHEET_MAX_ROWS:
                break
        sheets.append({"name": tb.get(T + "name") or f"Feuille {len(sheets) + 1}", "rows": _trim(grid)})
    return sheets


def read_csv(raw):
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            txt = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    sample = txt[:20000]
    try:
        delim = csv.Sniffer().sniff(sample, delimiters=";,\t|").delimiter
    except csv.Error:
        delim = max(";,\t|", key=sample.count)
    return [{"name": "Tableau", "rows": _trim(list(csv.reader(io.StringIO(txt), delimiter=delim)))}]


def read_sheet(name, raw):
    ext = os.path.splitext(name or "")[1].lower()
    if raw[:4] == b"\xd0\xcf\x11\xe0" or ext == ".xls":
        raise ValueError("Ancien format Excel (.xls) : ouvre le fichier dans Excel et enregistre-le en .xlsx (ou .csv), puis réessaie.")
    if raw[:2] == b"PK":
        try:
            names = zipfile.ZipFile(io.BytesIO(raw)).namelist()
        except zipfile.BadZipFile:
            raise ValueError("Fichier illisible.")
        if "xl/workbook.xml" in names:
            return read_xlsx(raw)
        if "content.xml" in names:
            return read_ods(raw)
        if any(n.startswith("Index/") for n in names):
            raise ValueError("Fichier Numbers : dans Numbers, Fichier → Exporter vers → Excel, puis réessaie.")
        raise ValueError("Format non reconnu : utilise un fichier .xlsx, .ods ou .csv.")
    return read_csv(raw)


IMPORT_ITEM = {k: v for k, v in SCHEMA["properties"].items() if k != "description"}
IMPORT_ITEM = dict(IMPORT_ITEM)
IMPORT_ITEM["id"] = {"type": "string"}
IMPORT_ITEM["confiance"] = {"type": "string", "enum": ["haute", "moyenne", "basse"],
                            "description": "haute seulement si tu identifies ce vin précis sans ambiguïté (producteur, cuvée, appellation)"}
IMPORT_ITEM["remarque"] = {"type": "string", "description": "Vide si tout est clair ; sinon une phrase courte : ce qui est incertain ou ce que tu as corrigé"}
IMPORT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["vins"],
    "properties": {"vins": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": list(IMPORT_ITEM.keys()), "properties": IMPORT_ITEM}}},
}


def complete_rows(rows):
    """Complète des lignes de tableau (dicts avec id + champs connus) en fiches, avec un niveau de confiance."""
    key = api_key()
    if not key:
        raise RuntimeError("Aucune clé API Anthropic configurée (ANTHROPIC_API_KEY ou config.json).")
    year = datetime.date.today().year
    lines = [json.dumps({k: v for k, v in r.items() if v not in (None, "", [])}, ensure_ascii=False) for r in rows]
    text = (f"Nous sommes en {year}. Voici des lignes du tableau Excel où quelqu'un a noté sa cave (un vin par ligne, JSON ; "
            "« rubrique » est le titre de section sous lequel la ligne apparaît dans le tableau). Pour chacune, remplis la fiche. "
            "Garde le nom, le domaine et le millésime tels qu'écrits ; corrige seulement une faute de frappe évidente et dis-le dans la remarque. "
            "Si une garde est donnée, garde-la. Ne devine jamais un millésime absent (null). "
            "Confiance haute uniquement si tu reconnais ce vin précis sans ambiguïté ; moyenne si le vin est plausible mais que "
            "le producteur ou la cuvée reste flou ; basse si la ligne est trop vague ou si tu ne reconnais pas le vin. "
            "Renvoie un objet par ligne, avec le même id.\n\n" + "\n".join(lines))
    body = {
        "model": MODEL,
        "max_tokens": 16000,
        "system": SYSTEM,
        "fallbacks": "default",
        "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": IMPORT_SCHEMA}},
        "messages": [{"role": "user", "content": [{"type": "text", "text": text}]}],
    }
    return call_json(body, key)


EXTRACT_ITEM = {
    "lignes": {"type": "array", "items": {"type": "integer"}, "description": "Numéros des lignes du tableau d'où vient ce vin"},
    "nom": {"type": "string", "description": "Nom de la cuvée ou du château"},
    "domaine": {"type": "string"},
    "appellation": {"type": "string"},
    "region": {"type": "string"},
    "pays": {"type": "string"},
    "couleur": {"type": "string", "enum": ["rouge", "blanc", "rosé", "effervescent"]},
    "cepages": {"type": "array", "items": {"type": "string"}},
    "millesime": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
    "non_millesime": {"type": "boolean", "description": "vrai si le tableau indique un vin sans année (NM, BSA)"},
    "quantite": {"anyOf": [{"type": "integer"}, {"type": "null"}], "description": "Nombre de bouteilles ; 1 si le tableau n'a pas de quantité (une ligne = une bouteille) ; null si illisible ou ambiguë"},
    "lieu": {"type": "string", "description": "Lieu de rangement indiqué dans le tableau, vide sinon"},
    "contenance": SCHEMA["properties"]["contenance"],
    "garde_debut": SCHEMA["properties"]["garde_debut"],
    "garde_fin": SCHEMA["properties"]["garde_fin"],
    "prix": {"anyOf": [{"type": "number"}, {"type": "null"}], "description": "Prix d'une bouteille en euros s'il est dans le tableau"},
    "notes": {"type": "string", "description": "Commentaire, emplacement précis tirés du tableau, vide sinon"},
    "accords": SCHEMA["properties"]["accords"],
    "classe": SCHEMA["properties"]["classe"],
    "confiance": IMPORT_ITEM["confiance"],
    "remarque": IMPORT_ITEM["remarque"],
}
EXTRACT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["vins"],
    "properties": {"vins": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": list(EXTRACT_ITEM.keys()), "properties": EXTRACT_ITEM}}},
}


def extract_rows(rows, titres=None, contexte=None, lieux=None):
    """Laisse l'IA lire des lignes brutes de tableau (numéro + cellules) et en tirer des fiches."""
    key = api_key()
    if not key:
        raise RuntimeError("Aucune clé API Anthropic configurée (ANTHROPIC_API_KEY ou config.json).")
    year = datetime.date.today().year
    fmt = lambda r: f"L{r.get('l')}: " + " | ".join(str(c) for c in (r.get("c") or []))
    text = (f"Nous sommes en {year}. Voici un extrait du tableau Excel où quelqu'un a noté sa cave. Chaque ligne commence par son numéro, "
            "les cellules sont séparées par « | ». Le tableau peut être en vrac : titres de section (région, couleur), lignes vides, totaux, "
            "plusieurs infos dans une même cellule, abréviations. Extrais chaque vin en stock (une fiche par vin, millésime et contenance ; si le même vin "
            "apparaît sur plusieurs lignes, une seule fiche avec toutes les lignes et la quantité totale, sauf s'il est rangé dans des lieux différents). "
            "Ignore titres, totaux et lignes qui ne sont pas des vins ; une ligne à 0 bouteille donne quantite = 0. "
            "Garde le nom, le domaine et le millésime tels qu'écrits (corrige seulement une faute évidente et dis-le dans la remarque) ; "
            "ne devine jamais un millésime absent. Si une garde est donnée, garde-la, sinon estime-la. "
            "Confiance haute uniquement si tu reconnais ce vin précis sans ambiguïté et que la ligne est claire ; moyenne si le producteur ou la cuvée "
            "reste flou ; basse si la ligne est trop vague ou que tu as dû interpréter.\n")
    if lieux:
        text += "Lieux de rangement connus : " + ", ".join(lieux) + ".\n"
    if titres:
        text += "Titres des colonnes : " + " | ".join(str(c) for c in titres) + "\n"
    if contexte:
        text += "Lignes juste avant l'extrait (contexte, ne pas extraire) :\n" + "\n".join(fmt(r) for r in contexte) + "\n"
    text += "\nExtrait :\n" + "\n".join(fmt(r) for r in rows)
    body = {
        "model": MODEL,
        "max_tokens": 32000,
        "system": SYSTEM,
        "fallbacks": "default",
        "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": EXTRACT_SCHEMA}},
        "messages": [{"role": "user", "content": [{"type": "text", "text": text}]}],
    }
    return call_json(body, key)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=STATIC, **kw)

    def translate_path(self, path):
        # les photos sont à côté des données, pas dans le bundle
        clean = path.split("?")[0].split("#")[0]
        if clean.startswith("/photos/"):
            name = os.path.basename(clean)
            return os.path.join(PHOTOS, name)
        return super().translate_path(path)

    def log_message(self, fmt, *args):  # silence
        pass

    def end_headers(self):
        # la page ne doit jamais être servie depuis le cache du navigateur (sinon les mises à jour n'apparaissent pas)
        if not self.path.startswith("/photos/"):
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        super().end_headers()

    def do_OPTIONS(self):
        # pré-vol CORS pour l'envoi du catalogue depuis le marque-page (page cagc.fr -> cave locale)
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "86400")
        self.end_headers()

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/data":
            if os.path.exists(DATA):
                with open(DATA, "r", encoding="utf-8") as f:
                    return self._json(200, json.load(f))
            return self._json(200, None)
        if path == "/api/config":
            cat = None
            if os.path.exists(CATALOGUE):
                try:
                    with open(CATALOGUE, "r", encoding="utf-8") as f:
                        c = json.load(f)
                    cat = {"maj": c.get("maj"), "n": len(c.get("produits", []))}
                except Exception:
                    cat = None
            return self._json(200, {"ai": bool(api_key()), "model": MODEL, "chat_model": chat_model(),
                                    "accords": ACCORDS, "has_data": os.path.exists(DATA), "shop": SHOP_URL,
                                    "catalogue_dir": CATALOGUE_DIR, "catalogue": cat})
        if path == "/api/maj":
            return self._json(200, maj.state())
        if path == "/":
            self.path = "/index.html"
        if path in ("/data.json", "/config.json", "/server.py", "/maj.py", "/catalogue.json"):
            return self._json(404, {"error": "not found"})
        return super().do_GET()

    def do_PUT(self):
        if self.path.split("?")[0] != "/api/data":
            return self._json(404, {"error": "not found"})
        try:
            obj = self._body()
        except Exception as e:
            return self._json(400, {"error": str(e)})
        tmp = DATA + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, DATA)
        return self._json(200, {"ok": True})

    def do_POST(self):
        path = self.path.split("?")[0]
        try:
            body = self._body()
        except Exception as e:
            return self._json(400, {"error": str(e)})
        if path in ("/api/maj/chercher", "/api/maj/installer"):
            # seulement depuis la page de la cave, pas depuis un autre site ouvert dans le navigateur
            origin = self.headers.get("Origin")
            if origin and origin.split("://")[-1] != self.headers.get("Host"):
                return self._json(403, {"error": "refusé"})
            if path.endswith("chercher"):
                maj.prepare()
                return self._json(200, maj.state())
            if not maj.state()["prete"]:
                return self._json(409, {"error": "aucune mise à jour prête"})
            self._json(200, {"ok": True})
            threading.Timer(0.5, maj.install, kwargs={"page_open": True}).start()
            return
        if path == "/api/identify":
            try:
                return self._json(200, identify(body.get("image"), body.get("hints"), body.get("model"), bool(body.get("lot"))))
            except Exception as e:
                return self._json(502, {"error": str(e)})
        if path == "/api/reconcile":
            lectures = body.get("lectures") or []
            if not isinstance(lectures, list) or len(lectures) < 2:
                return self._json(400, {"error": "il faut au moins deux lectures"})
            try:
                return self._json(200, reconcile(lectures))
            except Exception as e:
                return self._json(502, {"error": str(e)})
        if path == "/api/describe":
            ws = body.get("wines") or []
            if not isinstance(ws, list) or not ws:
                return self._json(400, {"error": "aucun vin"})
            try:
                out = describe(ws[:25])
                m = out.get("_meta", {})
                print(f"[{datetime.datetime.now():%H:%M:%S}] descriptions : {len(out.get('vins', []))} vins, {m.get('input_tokens')} + {m.get('output_tokens')} tokens")
                return self._json(200, out)
            except Exception as e:
                return self._json(502, {"error": str(e)})
        if path == "/api/sheet":
            # tableau Excel / ODS / CSV envoyé en base64 -> lignes de cellules (texte)
            try:
                raw = base64.b64decode(body.get("data") or "")
                if not raw:
                    return self._json(400, {"error": "fichier vide"})
                return self._json(200, {"sheets": read_sheet(body.get("name"), raw)})
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            except Exception as e:
                return self._json(400, {"error": f"Lecture impossible : {e}"})
        if path == "/api/import/extract":
            rows = body.get("rows") or []
            if not isinstance(rows, list) or not rows:
                return self._json(400, {"error": "aucune ligne"})
            try:
                out = extract_rows(rows[:40], body.get("titres"), (body.get("contexte") or [])[:3], body.get("lieux"))
                m = out.get("_meta", {})
                print(f"[{datetime.datetime.now():%H:%M:%S}] lecture tableau par l'IA : {len(rows)} lignes -> {len(out.get('vins', []))} vins, {m.get('input_tokens')} + {m.get('output_tokens')} tokens")
                return self._json(200, out)
            except Exception as e:
                return self._json(502, {"error": str(e)})
        if path == "/api/import/complete":
            rows = body.get("rows") or []
            if not isinstance(rows, list) or not rows:
                return self._json(400, {"error": "aucune ligne"})
            try:
                out = complete_rows(rows[:15])
                m = out.get("_meta", {})
                print(f"[{datetime.datetime.now():%H:%M:%S}] import tableau : {len(out.get('vins', []))} vins, {m.get('input_tokens')} + {m.get('output_tokens')} tokens")
                return self._json(200, out)
            except Exception as e:
                return self._json(502, {"error": str(e)})
        if path == "/api/config":
            # enregistre (ou efface) la clé API dans config.json, jamais renvoyée au navigateur
            cfg = config()
            if "anthropic_api_key" in body:
                cfg["anthropic_api_key"] = (body.get("anthropic_api_key") or "").strip()
            if "chat_model" in body:
                cfg["chat_model"] = body.get("chat_model") if body.get("chat_model") in MODELS else ""
            cfg.pop("shop_email", None)
            cfg.pop("shop_password", None)
            with open(CONFIG, "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=2)
            return self._json(200, {"ok": True, "ai": bool(api_key())})
        if path == "/api/shop/import":
            # page HTML envoyée par le formulaire des réglages ou par le marque-page
            html_src = body.get("html") or ""
            print(f"[{datetime.datetime.now():%H:%M:%S}] import catalogue reçu : {len(html_src)//1024} Ko, page « {body.get('name', '')} »")
            if "product-miniature" not in html_src and "js-product" not in html_src:
                return self._json(400, {"error": "Cette page ne ressemble pas à une page de catalogue (aucun produit trouvé)."})
            os.makedirs(CATALOGUE_DIR, exist_ok=True)
            name = re.sub(r"[^\w\- ]+", "", (body.get("name") or "page")).strip()[:60] or "page"
            if body.get("replace", True):
                for f in os.listdir(CATALOGUE_DIR):
                    if f.lower().endswith((".html", ".htm")):
                        os.remove(os.path.join(CATALOGUE_DIR, f))
            with open(os.path.join(CATALOGUE_DIR, name + ".html"), "w", encoding="utf-8") as f:
                f.write(html_src)
            try:
                c = shop_sync()
                print(f"[{datetime.datetime.now():%H:%M:%S}] catalogue : {len(c['produits'])} vins")
                return self._json(200, {"ok": True, "n": len(c["produits"]), "maj": c["maj"], "pages": c["pages"]})
            except Exception as e:
                print(f"[{datetime.datetime.now():%H:%M:%S}] import catalogue : échec {e}")
                return self._json(502, {"error": str(e)})
        if path == "/api/shop/sync":
            try:
                c = shop_sync()
                return self._json(200, {"ok": True, "n": len(c["produits"]), "maj": c["maj"], "pages": c["pages"]})
            except Exception as e:
                return self._json(502, {"error": str(e)})
        if path == "/api/chat":
            msgs = body.get("messages") or []
            if not isinstance(msgs, list) or not msgs:
                return self._json(400, {"error": "messages manquants"})
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            def out(line):
                try:
                    self.wfile.write((line + "\n").encode("utf-8"))
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    raise
            try:
                chat_stream([{"role": m.get("role"), "content": m.get("content")} for m in msgs], out)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:
                try:
                    out(json.dumps({"error": str(e)}))
                except Exception:
                    pass
            return
        if path == "/api/photo":
            os.makedirs(PHOTOS, exist_ok=True)
            name = f"{int(datetime.datetime.now().timestamp() * 1000)}.jpg"
            try:
                raw = base64.b64decode(body["data"])
            except Exception as e:
                return self._json(400, {"error": str(e)})
            with open(os.path.join(PHOTOS, name), "wb") as f:
                f.write(raw)
            return self._json(200, {"path": f"photos/{name}"})
        return self._json(404, {"error": "not found"})


class Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    # sous Windows, cette option laisserait deux caves tourner sur le même port
    allow_reuse_address = os.name != "nt"


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return None


def install_https():
    """Certificats racine pour les appels HTTPS (API, site du caviste).

    Dans l'exécutable, Python cherche ses certificats au chemin de la machine qui l'a construit
    (Homebrew, runner GitHub), absent ailleurs : « certificate verify failed ». On ajoute donc
    ceux du système (macOS et Linux en fournissent un fichier ; Windows passe par son magasin).
    """
    try:
        ctx = ssl.create_default_context()
    except Exception:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    extra = [os.environ.get("CAVE_CA_FILE"), "/etc/ssl/cert.pem", "/private/etc/ssl/cert.pem",
             "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt"]
    try:
        import certifi  # présent seulement s'il est installé
        extra.append(certifi.where())
    except Exception:
        pass
    for path in extra:
        if path and os.path.exists(path):
            try:
                ctx.load_verify_locations(cafile=path)
            except Exception:
                pass
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx)))


def reserve_port():
    """Le serveur, ou None si la cave tourne déjà. Après une mise à jour, laisse à l'ancienne le temps de se fermer."""
    for attempt in range(30 if maj.DEPUIS else 1):
        if attempt:
            time.sleep(0.5)
        try:
            return Server((HOST, PORT), Handler)
        except OSError:
            pass
    return None


def main():
    if "--version" in sys.argv[1:]:
        # essai d'une version téléchargée avant de l'installer : la page doit être embarquée
        if not os.path.exists(os.path.join(STATIC, "index.html")):
            sys.exit(1)
        print("Cave", maj.VERSION)
        return
    install_https()
    os.makedirs(PHOTOS, exist_ok=True)
    url = f"http://127.0.0.1:{PORT}/"
    srv = reserve_port()
    if srv is None:
        # déjà lancé (double-clic deux fois) : on ouvre juste le navigateur
        print(f"La cave tourne déjà : {url}")
        webbrowser.open(url)
        return
    maj.at_start()   # ne revient pas si une mise à jour s'installe : l'appli est relancée
    print(f"Cave {maj.VERSION} : {url}   (données : {DATA})")
    ip = lan_ip()
    if HOST == "0.0.0.0" and ip:
        print(f"Depuis un téléphone sur le même wifi : http://{ip}:{PORT}/")
    print("Reconnaissance photo :", "activée" if api_key() else "désactivée (pas de clé API)")
    print("Ctrl+C pour arrêter.")
    if not os.environ.get("NO_BROWSER") and not maj.SANS_PAGE:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nArrêt.")


if __name__ == "__main__":
    main()
