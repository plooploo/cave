#!/usr/bin/env python3
"""Mini serveur local pour la cave à vins.

- Sert index.html et le dossier photos/.
- Persiste les données dans data.json (même dossier), écriture atomique.
- /api/identify : envoie une photo d'étiquette (et/ou des indices texte) à Claude
  et renvoie une fiche vin structurée (nom, appellation, millésime, garde, accords...).

Aucune dépendance : python3 standard suffit.
Clé API : variable d'environnement ANTHROPIC_API_KEY, ou fichier config.json
{"anthropic_api_key": "sk-ant-..."} à côté de ce script.
"""
import datetime
import json
import os
import socket
import sys
import threading
import html as htmllib
import re
import urllib.error
import urllib.request
import webbrowser
from http.server import HTTPServer, SimpleHTTPRequestHandler
from socketserver import ThreadingMixIn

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

MODEL = "claude-opus-5-5"
MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"}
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
        "garde_debut": {"anyOf": [{"type": "integer"}, {"type": "null"}], "description": "Année à partir de laquelle le vin est bon à boire"},
        "garde_fin": {"anyOf": [{"type": "integer"}, {"type": "null"}], "description": "Dernière année conseillée pour le boire"},
        "accords": {"type": "array", "items": {"type": "string", "enum": ACCORDS}},
        "classe": {"type": "integer", "enum": [1, 2, 3, 4, 5],
                   "description": "Niveau du vin : 1 vin de table / IGP du quotidien, 2 appellation courante, 3 villages / cru bourgeois / cuvée sélectionnée, 4 premier cru / cru classé / grande cuvée de domaine réputé, 5 grand cru / vin d'exception"},
        "description": {"type": "string", "description": "Deux phrases max : style du vin, conseil de service"},
        "confiance": {"type": "string", "enum": ["haute", "moyenne", "basse"]},
    },
    "required": ["nom", "domaine", "appellation", "region", "pays", "couleur", "cepages", "millesime",
                 "garde_debut", "garde_fin", "accords", "classe", "description", "confiance"],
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
    "l'utilisateur pourrait te demander ensuite), séparées par ` | `. Exemple : `>> Et avec un dessert ? | Plutôt un blanc`"
)

# Tarif indicatif (dollars par million de tokens) pour afficher le coût d'une réponse.
PRICE = {"input": 5.0, "output": 25.0, "cache_read": 0.5, "cache_write": 6.25, "search": 10.0 / 1000}


def cost_cents(usage, searches=0):
    u = usage or {}
    d = (u.get("input_tokens") or 0) * PRICE["input"] + (u.get("output_tokens") or 0) * PRICE["output"] \
        + (u.get("cache_read_input_tokens") or 0) * PRICE["cache_read"] \
        + (u.get("cache_creation_input_tokens") or 0) * PRICE["cache_write"]
    return round(d / 1e6 * 100 + searches * PRICE["search"] * 100, 2)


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


SHOP_WORDS = re.compile(r"achet|achat|acquérir|command|prix|coût|cout|budget|€|euro|cavist|catalogue|boutique|magasin|"
                        r"similaire|proche|ressembl|dans ce goût|dans ce style|manque|compl[ée]t|équilibr|cadeau|offrir|"
                        r"recommand|conseill.*(vin|bouteille).*(nouveau|autre)|trouver|où", re.I)


def wants_catalogue(messages):
    """Le catalogue du caviste n'est envoyé que si la conversation parle d'acheter (il pèse lourd dans le contexte)."""
    users = [m.get("content", "") for m in messages if m.get("role") == "user"]
    recent = " ".join(c if isinstance(c, str) else "" for c in users[-3:])
    return bool(SHOP_WORDS.search(recent))


def chat_stream(messages, out):
    """Appelle Claude en streaming et écrit des lignes JSON dans `out` (une par événement)."""
    key = api_key()
    if not key:
        out(json.dumps({"error": "Aucune clé API Anthropic configurée (Réglages)."}))
        return
    today = datetime.date.today().isoformat()
    chat_model = (config().get("chat_model") or "").strip()
    body = {
        "model": chat_model if chat_model in MODELS else MODEL,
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
    cents = cost_cents(usage, searches)
    print(f"[{datetime.datetime.now():%H:%M:%S}] sommelier : {usage.get('input_tokens', 0)} + {usage.get('output_tokens', 0)} tokens, "
          f"{searches} recherche(s), ≈ {cents:.1f} c")
    out(json.dumps({"done": True, "cents": cents, "searches": searches}))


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


def identify(image, hints, model=None):
    """image: {"data": base64, "media_type": "image/jpeg"} ou None ; hints: dict de champs connus."""
    key = api_key()
    if not key:
        raise RuntimeError("Aucune clé API Anthropic configurée (ANTHROPIC_API_KEY ou config.json).")
    content = []
    if image:
        content.append({"type": "image", "source": {"type": "base64",
                                                     "media_type": image.get("media_type", "image/jpeg"),
                                                     "data": image["data"]}})
    year = datetime.date.today().year
    text = f"Nous sommes en {year}. "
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
        "output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
        "messages": [{"role": "user", "content": content}],
    }
    return call_json(body, key)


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
            cfg = config()
            cat = None
            if os.path.exists(CATALOGUE):
                try:
                    with open(CATALOGUE, "r", encoding="utf-8") as f:
                        c = json.load(f)
                    cat = {"maj": c.get("maj"), "n": len(c.get("produits", []))}
                except Exception:
                    cat = None
            cm = (cfg.get("chat_model") or "").strip()
            return self._json(200, {"ai": bool(api_key()), "model": MODEL, "chat_model": cm if cm in MODELS else MODEL,
                                    "accords": ACCORDS, "has_data": os.path.exists(DATA), "shop": SHOP_URL,
                                    "catalogue_dir": CATALOGUE_DIR, "catalogue": cat})
        if path == "/":
            self.path = "/index.html"
        if path in ("/data.json", "/config.json", "/server.py", "/catalogue.json"):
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
        if path == "/api/identify":
            try:
                return self._json(200, identify(body.get("image"), body.get("hints"), body.get("model")))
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
            import base64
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


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return None


def main():
    os.makedirs(PHOTOS, exist_ok=True)
    url = f"http://127.0.0.1:{PORT}/"
    try:
        srv = Server((HOST, PORT), Handler)
    except OSError:
        # déjà lancé (double-clic deux fois) : on ouvre juste le navigateur
        print(f"La cave tourne déjà : {url}")
        webbrowser.open(url)
        return
    print(f"Cave : {url}   (données : {DATA})")
    ip = lan_ip()
    if HOST == "0.0.0.0" and ip:
        print(f"Depuis un téléphone sur le même wifi : http://{ip}:{PORT}/")
    print("Reconnaissance photo :", "activée" if api_key() else "désactivée (pas de clé API)")
    print("Ctrl+C pour arrêter.")
    if not os.environ.get("NO_BROWSER"):
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nArrêt.")


if __name__ == "__main__":
    main()
