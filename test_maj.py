"""Essai réel de la mise à jour : une version « ancienne » installée se remplace par une « nouvelle ».

À lancer après PyInstaller (dist/Cave ou dist/Cave.exe doit exister). Reconstruit l'appli en version 99.0,
la propose sur un faux GitHub local, et vérifie l'échange, la relance et la conservation des données.
"""
import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile

import maj

ROOT = os.path.dirname(os.path.abspath(__file__))
WIN = os.name == "nt"
NAME = "Cave.exe" if WIN else "Cave"
PORT = 18766
BASE = f"http://127.0.0.1:{PORT}"
FAKE = {"release": {}, "zip": b""}


class Fake(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = FAKE["zip"] if self.path == "/zip" else json.dumps(FAKE["release"]).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def build(version, out):
    src = os.path.join(out, "src")
    os.makedirs(src)
    for f in ("server.py", "maj.py", "index.html", "icon.svg", "apple-touch-icon.png"):
        shutil.copy(os.path.join(ROOT, f), src)
    p = os.path.join(src, "maj.py")
    with open(p, encoding="utf-8") as f:
        s = f.read()
    assert f'VERSION = "{maj.VERSION}"' in s
    with open(p, "w", encoding="utf-8") as f:
        f.write(s.replace(f'VERSION = "{maj.VERSION}"', f'VERSION = "{version}"', 1))
    sep = ";" if WIN else ":"
    data = [a for f in ("index.html", "icon.svg", "apple-touch-icon.png") for a in ("--add-data", f"{f}{sep}.")]
    subprocess.run([sys.executable, "-m", "PyInstaller", "--onefile", "--name", "Cave", *data, "server.py"],
                   cwd=src, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return os.path.join(src, "dist", NAME)


def offer(exe, version, port, digest=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(exe, NAME)
    FAKE["zip"] = buf.getvalue()
    FAKE["release"] = {"tag_name": "v" + version, "assets": [{
        "name": maj.ASSET, "state": "uploaded", "browser_download_url": f"http://127.0.0.1:{port}/zip",
        "digest": digest or "sha256:" + hashlib.sha256(FAKE["zip"]).hexdigest()}]}


def call(path, method="GET", headers=None):
    req = urllib.request.Request(BASE + path, method=method, headers=headers or {}, data=b"" if method == "POST" else None)
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


def wait_state(ok, seconds=120):
    end = time.time() + seconds
    last = None
    while time.time() < end:
        try:
            last = call("/api/maj")
            if ok(last):
                return last
        except Exception as e:
            last = e
        time.sleep(0.5)
    raise SystemExit(f"ÉCHEC : état attendu jamais atteint, dernier état {last}")


def stop(proc, exe):
    if WIN:   # la version relancée est un autre processus
        subprocess.run(["taskkill", "/F", "/T", "/IM", NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        # la version en place est l'enfant du lanceur PyInstaller
        subprocess.run(["pkill", "-f", exe], check=False)
    try:
        proc.wait(20)
    except subprocess.TimeoutExpired:
        proc.kill()
    end = time.time() + 20
    while time.time() < end:
        try:
            call("/api/maj")
            time.sleep(0.3)
        except Exception:
            return


def main():
    built = os.path.join(ROOT, "dist", NAME)
    if maj.probe(built) != maj.VERSION:
        raise SystemExit(f"ÉCHEC : {built} absent ou d'une autre version")
    tmp = tempfile.mkdtemp(prefix="essai cave é ")   # espace et accent dans le chemin, comme chez les gens
    fake = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    port = fake.server_address[1]
    env = dict(os.environ, PORT=str(PORT), HOST="127.0.0.1", NO_BROWSER="1", CAVE_MAJ_URL=f"http://127.0.0.1:{port}/latest")
    print("Construction de la version 99.0...", flush=True)
    new = build("99.0", os.path.join(tmp, "b"))

    def install_old(name):
        d = os.path.join(tmp, name)
        os.makedirs(os.path.join(d, "photos"))
        exe = os.path.join(d, NAME)
        shutil.copy(built, exe)
        files = {"data.json": b'{"wines": [{"nom": "T\xc3\xa9moin"}]}', "config.json": b'{"anthropic_api_key": "essai"}',
                 os.path.join("photos", "1.jpg"): b"photo"}
        for f, c in files.items():
            with open(os.path.join(d, f), "wb") as h:
                h.write(c)

        def intact():
            for f, c in files.items():
                with open(os.path.join(d, f), "rb") as h:
                    assert h.read() == c, f"{f} a changé"
        return d, exe, intact

    def start(exe):
        return subprocess.Popen([exe], env=env, cwd=os.path.dirname(exe))

    def left(d, name):
        return os.path.exists(os.path.join(d, name))

    old_file, new_file = os.path.basename(maj_name("-ancienne")), os.path.basename(maj_name("-nouvelle"))

    # 1. mise à jour au lancement
    offer(new, "99.0", port)
    d, exe, intact = install_old("lancement")
    p = start(exe)
    try:
        s = wait_state(lambda s: s["version"] == "99.0")
        assert s["depuis"] == maj.VERSION, s
        assert call("/api/data")["wines"][0]["nom"] == "Témoin"
        end = time.time() + 15
        while left(d, old_file) and time.time() < end:
            time.sleep(0.5)
        assert not left(d, old_file) and not left(d, new_file), os.listdir(d)
        intact()
    finally:
        stop(p, exe)
    assert maj.probe(exe) == "99.0"
    print("OK  mise à jour au lancement, données intactes", flush=True)

    # 2. mise à jour depuis la page, appli déjà ouverte
    FAKE["release"] = {"tag_name": "v" + maj.VERSION, "assets": []}
    d, exe, intact = install_old("page")
    p = start(exe)
    try:
        s = wait_state(lambda s: True)
        assert s["version"] == maj.VERSION and not s["prete"] and not s["erreur"], s
        offer(new, "99.0", port)
        assert call("/api/maj/chercher", "POST")["prete"] == "99.0"
        try:
            call("/api/maj/installer", "POST", {"Origin": "https://autre-site.example"})
            raise SystemExit("ÉCHEC : un autre site peut lancer l'installation")
        except urllib.error.HTTPError as e:
            assert e.code == 403
        call("/api/maj/installer", "POST", {"Origin": BASE})
        wait_state(lambda s: s["version"] == "99.0")
        intact()
    finally:
        stop(p, exe)
    print("OK  mise à jour depuis la page", flush=True)

    # 3. mauvaises mises à jour : l'ancienne version reste en place et démarre
    bad = os.path.join(tmp, "casse")
    with open(bad, "wb") as f:
        f.write(b"pas un programme")
    for label, args in (("fichier abîmé", (new, "99.0", port, "sha256:0")), ("programme qui ne démarre pas", (bad, "99.0", port)),
                        ("version qui ne correspond pas", (new, "98.0", port))):
        offer(*args)
        d, exe, intact = install_old(label)
        p = start(exe)
        try:
            s = wait_state(lambda s: True)
            assert s["version"] == maj.VERSION and s["erreur"] and not s["prete"], s
            assert not left(d, new_file)
            intact()
        finally:
            stop(p, exe)
        print(f"OK  {label} : refusé, l'ancienne version démarre", flush=True)

    # 4. pas de réseau
    fake.shutdown()
    fake.server_close()
    d, exe, intact = install_old("hors ligne")
    p = start(exe)
    try:
        s = wait_state(lambda s: True)
        assert s["version"] == maj.VERSION and s["erreur"], s
    finally:
        stop(p, exe)
    print("OK  sans internet, l'appli démarre", flush=True)
    shutil.rmtree(tmp, ignore_errors=True)


def maj_name(suffix):
    return "Cave" + suffix + (".exe" if WIN else "")


if __name__ == "__main__":
    main()
