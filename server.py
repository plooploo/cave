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
        with urllib.request.urlopen(req, timeout=120) as r:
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

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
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
            return self._json(200, {"ai": bool(api_key()), "model": MODEL, "accords": ACCORDS,
                                    "has_data": os.path.exists(DATA)})
        if path == "/":
            self.path = "/index.html"
        if path in ("/data.json", "/config.json", "/server.py"):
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
        if path == "/api/config":
            # enregistre (ou efface) la clé API dans config.json, jamais renvoyée au navigateur
            key = (body.get("anthropic_api_key") or "").strip()
            cfg = {}
            if os.path.exists(CONFIG):
                try:
                    with open(CONFIG, "r", encoding="utf-8") as f:
                        cfg = json.load(f)
                except Exception:
                    cfg = {}
            cfg["anthropic_api_key"] = key
            with open(CONFIG, "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=2)
            return self._json(200, {"ok": True, "ai": bool(api_key())})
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
