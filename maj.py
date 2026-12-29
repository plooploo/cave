"""Mise à jour automatique de l'exécutable Cave (Mac et Windows).

Au lancement, puis toutes les 6 heures, l'appli demande à GitHub la dernière release publiée.
S'il y a plus récent : téléchargement du zip de la plateforme, contrôle de l'empreinte SHA-256,
essai du nouveau programme (« Cave --version »), puis échange des fichiers et relance.
Seul l'exécutable est remplacé : data.json, photos/ et config.json ne sont jamais touchés.

Lancée depuis les sources (start.command, start.bat), l'appli ne se met pas à jour seule.
CAVE_MAJ_URL remplace l'adresse interrogée (sert aux tests).
"""
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile

VERSION = "2.2"   # à augmenter avant chaque tag : le tag vX.Y doit correspondre (vérifié par GitHub Actions)

URL = os.environ.get("CAVE_MAJ_URL") or "https://api.github.com/repos/plooploo/cave/releases/latest"
FROZEN = bool(getattr(sys, "frozen", False))
WINDOWS = os.name == "nt"
ASSET = "Cave-Windows.zip" if WINDOWS else "Cave-Mac.zip"
MEMBER = "Cave.exe" if WINDOWS else "Cave"

EXE = os.path.abspath(sys.executable)
_stem, _ext = os.path.splitext(EXE) if WINDOWS else (EXE, "")
NEW = _stem + "-nouvelle" + _ext     # téléchargée et essayée, prête à prendre la place
OLD = _stem + "-ancienne" + _ext     # version remplacée, effacée au lancement suivant

INTERVAL = 6 * 3600
MAX_SIZE = 200 * 1024 * 1024

DEPUIS = os.environ.pop("CAVE_MAJ_DEPUIS", "")          # version d'avant, si on vient d'être relancé
SANS_PAGE = bool(os.environ.pop("CAVE_MAJ_SANS_PAGE", ""))  # relance depuis la page : elle est déjà ouverte

_lock = threading.Lock()
_ready = ""      # version prête à installer
_error = ""
_checked = False


def _num(v):
    return tuple(int(x) for x in v.split("."))


def newer(v, than=VERSION):
    a, b = _num(v), _num(than)
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def state():
    return {"version": VERSION, "auto": FROZEN, "prete": _ready, "erreur": _error,
            "verifiee": _checked, "depuis": DEPUIS}


def _get(url, timeout, deadline=None, limit=MAX_SIZE):
    req = urllib.request.Request(url, headers={"User-Agent": "Cave", "Accept": "*/*"})
    out = io.BytesIO()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        while True:
            chunk = r.read(65536)
            if not chunk:
                return out.getvalue()
            out.write(chunk)
            if out.tell() > limit:
                raise ValueError("fichier trop gros")
            if deadline and time.monotonic() > deadline:
                raise TimeoutError("connexion trop lente")


def latest(timeout=5):
    """(version, asset) si une release plus récente existe pour cette plateforme, sinon None."""
    rel = json.loads(_get(URL, timeout, limit=4 * 1024 * 1024).decode("utf-8"))
    m = re.fullmatch(r"v?(\d+(?:\.\d+)*)", rel.get("tag_name") or "")
    if not m or not newer(m.group(1)):
        return None
    for a in rel.get("assets") or []:
        # le zip de l'autre plateforme arrive parfois avant : on réessaiera plus tard
        if a.get("name") == ASSET and a.get("state") == "uploaded":
            return m.group(1), a
    return None


def _env(**extra):
    """Environnement pour lancer un autre exécutable PyInstaller sans qu'il se croie notre sous-processus."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI_", "_MEIPASS"))}
    for k in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
        orig = env.pop(k + "_ORIG", None)
        if orig is not None:
            env[k] = orig
        elif FROZEN:
            env.pop(k, None)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    env.update(extra)
    return env


def _dll_reset():
    if WINDOWS:
        try:
            import ctypes
            ctypes.windll.kernel32.SetDllDirectoryW(None)
        except Exception:
            pass


def probe(path):
    """Version annoncée par un exécutable, "" s'il ne démarre pas sur cet ordinateur."""
    try:
        r = subprocess.run([path, "--version"], env=_env(), cwd=os.path.dirname(path), timeout=90,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        m = re.search(r"^Cave (\d+(?:\.\d+)*)\s*$", r.stdout.decode("utf-8", "replace"), re.M)
        return m.group(1) if r.returncode == 0 and m else ""
    except Exception:
        return ""


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def prepare(max_seconds=None):
    """Cherche et prépare la mise à jour. Renvoie la version prête, "" s'il n'y a rien de neuf."""
    global _ready, _error, _checked
    if not FROZEN:
        return ""
    with _lock:
        try:
            found = latest()
            _checked = True
            _error = ""
            if not found:
                return _ready
            version, asset = found
            if version == _ready:
                return _ready
            deadline = time.monotonic() + max_seconds if max_seconds else None
            raw = _get(asset["browser_download_url"], 20, deadline)
            if asset.get("digest") != "sha256:" + hashlib.sha256(raw).hexdigest():
                raise ValueError("téléchargement abîmé")
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                if z.getinfo(MEMBER).file_size > MAX_SIZE:
                    raise ValueError("fichier trop gros")
                data = z.read(MEMBER)
            _ready = ""
            _remove(NEW)
            with open(NEW, "wb") as f:
                f.write(data)
            os.chmod(NEW, 0o755)
            if probe(NEW) != version:
                _remove(NEW)
                raise ValueError(f"la version {version} ne démarre pas sur cet ordinateur")
            _ready = version
            return version
        except Exception as e:
            _error = str(e) or type(e).__name__
            return _ready


def install(page_open=False):
    """Met la version prête à la place de l'actuelle et relance. Ne revient qu'en cas d'échec."""
    global _ready, _error
    with _lock:
        try:
            _remove(OLD)
            os.rename(EXE, OLD)      # permis même pendant que le programme tourne, Windows compris
            try:
                os.rename(NEW, EXE)
                extra = {"CAVE_MAJ_DEPUIS": VERSION}
                if page_open:
                    extra["CAVE_MAJ_SANS_PAGE"] = "1"
                env = _env(**extra)
                sys.stdout.flush()
                if WINDOWS:
                    # pas de vrai exec sous Windows : nouvelle fenêtre, et celle-ci se ferme
                    _dll_reset()
                    subprocess.Popen([EXE], env=env, cwd=os.path.dirname(EXE),
                                     creationflags=subprocess.CREATE_NEW_CONSOLE)
                    os._exit(0)
                os.execve(EXE, [EXE], env)
            except OSError:
                if os.path.exists(EXE):
                    _remove(EXE)
                os.rename(OLD, EXE)
                raise
        except OSError as e:
            _ready = ""
            _error = f"installation impossible : {e}"
            print("Mise à jour :", _error)


def _clean_old():
    # sous Windows, l'ancienne version met un instant à se fermer
    for _ in range(20):
        if not os.path.exists(OLD):
            return
        _remove(OLD)
        time.sleep(0.5)


def _watch(first):
    time.sleep(first)
    while True:
        prepare()
        time.sleep(INTERVAL)


def at_start():
    """À appeler une fois le port réservé, avant d'ouvrir la page : installe la mise à jour s'il y en a une."""
    global _ready
    if not FROZEN:
        return
    threading.Thread(target=_clean_old, daemon=True).start()
    if DEPUIS:
        print(f"Cave a été mise à jour : version {VERSION}.")
    else:
        if os.path.exists(NEW):      # préparée la dernière fois, pas encore installée
            v = probe(NEW)
            if v and newer(v):
                _ready = v
            else:
                _remove(NEW)
        print("Recherche d'une mise à jour...")
        if prepare(max_seconds=45):
            print(f"Installation de la version {_ready}...")
            install()
    threading.Thread(target=_watch, args=(120 if _error else INTERVAL,), daemon=True).start()
