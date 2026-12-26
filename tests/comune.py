"""
Ambiente comune della suite end-to-end: variabili d'ambiente di prova, server MCP, mock e funzioni di controllo.

Va importato prima di tutto il resto (run_tests.py lo fa): configura l'ambiente all'import. Le aree di test
sono in tests/sezioni/, una per file.
"""

import asyncio
import importlib.util
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
S = Path(tempfile.mkdtemp(prefix="mcp-test-"))
DATA = S / "testdata"
os.environ.update(
    {
        "DATA_DIR": str(DATA),
        "HASS_URL": "http://127.0.0.1:18123",
        "HASS_TOKEN": "test-token",
        "WEB_ALLOW_PRIVATE_URLS": "false",
        "MCP_API_KEY": "chiave-test",
        "MCP_PORT": "18000",
        "MUSIC_START_TIMEOUT": "8",
        "HASS_CONFIRM_ENTITIES": "switch.caldaia",
        "HASS_BLOCKED_ENTITIES": "camera.*",
        "SMTP_HOST": "smtp.test",
        "SMTP_USER": "bot@test.it",
        "SMTP_PASSWORD": "pw",
        "OPENWA_URL": "http://127.0.0.1:18080",
        "OPENWA_API_KEY": "owa-key",
        "OPENWA_SESSION_ID": "3f6c1a2e-sessione",
        "GITHUB_TOKEN": "gh-test-token",
        "GITHUB_REPO_AUTORIZZATI": "andrea/progetto,andrea/altro-*",
        "GITHUB_URL": f"file://{S}/remoti",
        "GITHUB_API": "http://127.0.0.1:18080",
        "ECHO_BRIDGE_URL": "http://127.0.0.1:18124",
        "ECHO_BRIDGE_TOKEN": "bridge-token",
        "HASS_NOTIFY_SERVICE": "notify.mobile_app_test",
        "IMAP_HOST": "imap.test",
        "RADIO_BROWSER_URL": "http://127.0.0.1:18080",
        "METEO_DEFAULT_LOCALITA": "Siracusa",
        "CONFERMA_MIN_SECONDI": "0",  # i test rispondono subito; l'attesa minima è provata a parte
    }
)
os.environ.pop("HTTPS_PROXY", None)
os.environ.pop("https_proxy", None)
sys.path.insert(0, str(Path(__file__).parent))
import mocks  # noqa
import uvicorn

sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location("srv", ROOT / "mcp_server.py")
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
import smtplib  # noqa: E402

import nucleo.rete as n_rete  # noqa: E402
import nucleo.sandbox as n_sandbox  # noqa: E402
import tools.meteo as t_meteo  # noqa: E402
import tools.musica as t_musica  # noqa: E402
import tools.ricerca_web as t_ricerca  # noqa: E402
import tools.valute as t_valute  # noqa: E402


def patch_ovunque(nome, valore):
    """Sostituisce una funzione o costante in tutti i moduli del server che la importano."""
    for m in list(sys.modules.values()):
        if getattr(m, "__name__", "").split(".")[0] in ("nucleo", "tools", "srv") and hasattr(m, nome):
            setattr(m, nome, valore)


# --- reindirizza le API esterne ai mock ---
W = "http://127.0.0.1:18080"
CONV_TEST = "test"  # conversazione usata dai test quando non ne indicano una
SENZA_ID = object()  # segnaposto: chiama il tool senza id_conversazione
t_meteo.OPEN_METEO_URL = W + "/forecast"
t_meteo.OPEN_METEO_GEO_URL = W + "/geo"
t_ricerca.GOOGLE_NEWS_RSS = W + "/rss"
t_valute.FRANKFURTER_URLS = ["http://127.0.0.1:1/nope", W + "/fx"]
# Per i test web locali permettiamo gli URL privati solo per 127.0.0.1:18080 (via funzione)
_orig = n_rete.url_consentito


def url_test(url):
    if url.startswith(W):
        return True, ""
    return _orig(url)


patch_ovunque("url_consentito", url_test)
# nella sandbox 127.0.0.1 è la sandbox stessa: i servizi finti (sul 127.0.0.1 del server) si raggiungono dal proxy
n_sandbox.NO_PROXY_SANDBOX = "localhost"

# --- YouTube finto: gli URL audio puntano a un CDN inventato (li "suona" il bridge finto) ---


class FakeYT:
    cdn = "http://cdn.example"
    chiamate: list = []  # ("cerca", query) / ("stream", id): per i test sulle cache

    def cerca(self, q, n=5):
        self.chiamate.append(("cerca", q))
        return [
            t_musica.Brano(
                "AAAAAAAAAAA",
                "Bohemian Rhapsody (Official Video)",
                "Queen",
                "5:55",
                "A Night at the Opera",
                "https://img.example/opera.jpg",
            ),
            t_musica.Brano("ZZZZZZZZZZZ", "Altro", "X"),
        ]

    def simili(self, vid, n=30):
        return [
            t_musica.Brano(v, f"Simile {v[0]}", "Artista")
            for v in ["AAAAAAAAAAA", "BBBBBBBBBBB", "CCCCCCCCCCC", "DDDDDDDDDDD"]
        ]

    def stream(self, vid):
        self.chiamate.append(("stream", vid))
        return {
            "url": f"{self.cdn}/{vid}.m4a",
            "titolo": vid,
            "headers": {"User-Agent": "yt"},
            "durata": 355,
            "copertina": f"https://img.example/{vid}.jpg",
            "scaricabile": True,
        }


t_musica.LETTORE.yt = FakeYT()
# il download dei brani sul server è provato in sezioni/musica_locale.py; altrove il bridge riceve l'URL originale
t_musica.BRANI.abilitato = False

# --- SMTP finto ---
SMTP_LOG = []


class FakeSMTP:
    def __init__(self, host, port, timeout=None):
        SMTP_LOG.append(("connect", host, port))

    def starttls(self, context=None):
        SMTP_LOG.append(("starttls",))

    def login(self, utente, password):
        if password != "pw":
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")
        SMTP_LOG.append(("login", utente))

    def send_message(self, msg):
        SMTP_LOG.append(("send", msg))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


smtplib.SMTP = FakeSMTP

import re as re_t


def codice(t):
    m = re_t.search(r"codice_conferma='([0-9A-F]{6})'", t)
    return m.group(1) if m else ""


RIS = []  # (sezione, nome, esito, dettagli)
SEZIONE = ["generale"]


def sezione(nome):
    """Area a cui appartengono i controlli successivi (pytest la riporta come test separato)."""
    SEZIONE[0] = nome


def check(nome, cond, info=""):
    RIS.append((SEZIONE[0], nome, bool(cond), "" if cond else str(info)[:1500]))
    print(("✅" if cond else "❌"), nome, ("" if cond else f"\n     -> {str(info)[:1500]}"))


def testo(res):
    return "\n".join(c.text for c in res.content if c.type == "text")


async def serve(app, port):
    cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    s = uvicorn.Server(cfg)
    t = asyncio.create_task(s.serve())
    while not s.started:
        await asyncio.sleep(0.05)
    return s, t


def crea_remoti():
    """Repository 'GitHub' finti: bare repo locali raggiungibili con file:// (GITHUB_URL)."""
    import subprocess as sp

    for nome in ("andrea/progetto", "andrea/segreto"):
        bare = S / "remoti" / f"{nome}.git"
        sp.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
        lavoro = S / "seme" / nome
        sp.run(["git", "init", "-q", "-b", "main", str(lavoro)], check=True)
        (lavoro / "README.md").write_text(f"# {nome}\n")
        sp.run(["git", "-C", str(lavoro), "add", "-A"], check=True)
        sp.run(
            ["git", "-C", str(lavoro), "-c", "user.name=Seme", "-c", "user.email=s@e", "commit", "-q", "-m", "Primo"],
            check=True,
        )
        sp.run(["git", "-C", str(lavoro), "push", "-q", str(bare), "main"], check=True)


def crea_distribuzioni(cartella):
    """Node.js, Go e uv finti, con la stessa struttura dei pacchetti ufficiali."""
    import io as io_mod
    import json as json_mod
    import tarfile

    def tgz(dest, file):
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(dest, "w:gz") as tf:
            for nome, contenuto in file.items():
                dati = contenuto.encode()
                info = tarfile.TarInfo(nome)
                info.size = len(dati)
                info.mode = 0o755
                tf.addfile(info, io_mod.BytesIO(dati))

    (cartella / "node").mkdir(parents=True, exist_ok=True)
    (cartella / "node" / "index.json").write_text(
        json_mod.dumps(
            [
                {"version": "v23.0.0", "lts": False},
                {"version": "v22.1.0", "lts": "Jod"},
                {"version": "v20.5.0", "lts": "Iron"},
            ]
        )
    )
    for v in ("v22.1.0", "v20.5.0"):
        radice = f"node-{v}-linux-x64"
        tgz(
            cartella / "node" / v / f"{radice}.tar.gz",
            {f"{radice}/bin/node": f"#!/bin/sh\necho {v}\n", f"{radice}/bin/npm": "#!/bin/sh\necho 10.0.0\n"},
        )
    (cartella / "go").mkdir(parents=True, exist_ok=True)
    (cartella / "go" / "VERSION").write_text("go1.23.0\ntime 2026-01-01\n")
    tgz(
        cartella / "go" / "dl" / "go1.23.0.linux-amd64.tar.gz",
        {"go/bin/go": "#!/bin/sh\necho go version go1.23.0 linux/amd64\n"},
    )
    tgz(
        cartella / "uv" / "uv-x86_64-unknown-linux-gnu.tar.gz",
        {
            "uv-x86_64-unknown-linux-gnu/uv": (
                '#!/bin/sh\ncase "$1 $2" in\n'
                '  "python install") mkdir -p "$HOME/.local/share/uv/python/cpython-$3"; echo "Installed Python $3" ;;\n'
                '  "python find") echo "$HOME/.local/share/uv/python/cpython-$3/bin/python3" ;;\n'
                '  *) echo "uv $*" ;;\nesac\n'
            )
        },
    )


def log_remoto(nome, ramo="main"):
    import subprocess as sp

    r = sp.run(
        ["git", "--git-dir", str(S / "remoti" / f"{nome}.git"), "log", "--format=%s|%an", ramo],
        capture_output=True,
        text=True,
    )
    return r.stdout.strip().splitlines()
