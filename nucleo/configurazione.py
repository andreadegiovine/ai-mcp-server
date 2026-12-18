"""Configurazione generale: variabili d'ambiente, cartelle dati, fuso orario e logging."""

import logging
import os
import re
from datetime import timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None


# cartella del progetto (questo file è in nucleo/)
BASE_DIR = Path(__file__).resolve().parent.parent
if load_dotenv is not None:
    load_dotenv(BASE_DIR / ".env")


def env_str(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def env_bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "si", "sì", "on")


def env_lista(name: str, default: str = "") -> list[str]:
    return [x.strip() for x in env_str(name, default).split(",") if x.strip()]


def env_int(name: str, default: int) -> int:
    try:
        return int(env_str(name, str(default)))
    except ValueError:
        return default


MCP_HOST = env_str("MCP_HOST", "0.0.0.0")
MCP_PORT = env_int("MCP_PORT", 8000)
MCP_API_KEY = env_str("MCP_API_KEY")
# Moduli interattivi MCP ("elicitation"): richiedono un server con sessione e un client compatibile.
ENABLE_ELICITATION = env_bool("ENABLE_ELICITATION", True)
ELICITATION_TIMEOUT = env_int("ELICITATION_TIMEOUT", 300)

DATA_DIR = Path(env_str("DATA_DIR", str(BASE_DIR / "data"))).expanduser().resolve()
WORKSPACE_DIR = Path(env_str("WORKSPACE_DIR", str(DATA_DIR / "workspace"))).expanduser().resolve()

TZ_NAME = env_str("TIMEZONE", "Europe/Rome")
try:
    TZ = ZoneInfo(TZ_NAME)
except Exception:  # pragma: no cover - tzdata mancante
    TZ = timezone(timedelta(hours=1))

DISABLED_TOOLS = set(env_lista("DISABLED_TOOLS"))


# ----------------------------------------------------------------------------- logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
for _n in (
    "uvicorn",
    "uvicorn.access",
    "uvicorn.error",
    "httpx",
    "mcp.server.streamable_http_manager",
    "mcp.server.streamable_http",
    "mcp.server.lowlevel.server",
):
    logging.getLogger(_n).setLevel(logging.WARNING)
logger = logging.getLogger("mcp-server")


class _FiltroChiusuraSessione(logging.Filter):
    """Nasconde l'errore innocuo che la libreria MCP registra quando un client chiude una sessione."""

    def filter(self, record: logging.LogRecord) -> bool:
        exc = record.exc_info[1] if record.exc_info else None
        return not (
            record.getMessage().startswith("Error in standalone SSE writer")
            and type(exc).__name__ == "ClosedResourceError"
        )


logging.getLogger("mcp.server.streamable_http").addFilter(_FiltroChiusuraSessione())


# ----------------------------------------------------------------------------- segreti nei log
_SCHEMI_SEGRETI = [
    # token con prefisso noto (GitHub, OpenAI/Anthropic, Slack, Google) e JWT
    (re.compile(r"\b(gh[pousr]_|github_pat_|sk-|xox[abpr]-|AIza)[A-Za-z0-9_\-]{10,}"), r"\1***"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), "***jwt***"),
    # intestazioni di autenticazione
    (re.compile(r"(?i)\b(bearer|basic|token)\s+[A-Za-z0-9._~+/=\-]{12,}"), r"\1 ***"),
    # chiave=valore / chiave: valore con nomi tipici
    (
        re.compile(
            r"(?i)\b([\w\-]*(?:password|passwd|pwd|secret|token|api[_\-]?key|apikey|access[_\-]?key)[\w\-]*"
            r"[\"']?\s*[=:]\s*[\"']?)([^\s\"'&,;]{4,})"
        ),
        r"\1***",
    ),
    # curl -u utente:password
    (re.compile(r"((?:\s-u|--user)\s+[^\s:]+):\S+"), r"\1:***"),
    # credenziali negli URL (https://utente:password@host)
    (re.compile(r"(\b[a-z][a-z0-9+.\-]*://[^/\s:@]+):[^/\s@]+@"), r"\1:***@"),
]
_NOMI_SEGRETI = re.compile(r"(?i)(token|secret|password|passwd|api_?key|segreto|chiave)")


def _segreti_ambiente() -> list[str]:
    """Valori delle variabili d'ambiente che sembrano segreti (es. HASS_TOKEN), da non scrivere mai nei log."""
    return sorted({v for k, v in os.environ.items() if _NOMI_SEGRETI.search(k) and len(v) >= 8}, key=len, reverse=True)


def maschera_segreti(testo: str) -> str:
    """Sostituisce con *** token, password e chiavi riconoscibili in un testo destinato ai log."""
    for valore in _segreti_ambiente():
        if valore in testo:
            testo = testo.replace(valore, "***")
    for schema, sostituto in _SCHEMI_SEGRETI:
        testo = schema.sub(sostituto, testo)
    return testo


def _maschera_record(record: logging.LogRecord) -> None:
    """Maschera i segreti nel messaggio e nel traceback di una riga di log."""
    try:
        messaggio = record.getMessage()
        mascherato = maschera_segreti(messaggio)
        if mascherato != messaggio:
            record.msg, record.args = mascherato, ()
        if record.exc_info and not record.exc_text:
            record.exc_text = maschera_segreti(logging.Formatter().formatException(record.exc_info))
    except Exception:
        pass


# Ogni riga di log viene mascherata appena creata, qualunque sia il gestore che la scrive (console, journald, file,
# gestori aggiunti dopo da uvicorn o da pytest): comandi del terminale, URL, errori con traceback.
_crea_record_originale = logging.getLogRecordFactory()


def _crea_record(*args, **kwargs) -> logging.LogRecord:
    record = _crea_record_originale(*args, **kwargs)
    _maschera_record(record)
    return record


if getattr(_crea_record_originale, "__name__", "") != "_crea_record":  # una sola volta anche se ricaricato
    logging.setLogRecordFactory(_crea_record)


def suggerimento_permessi() -> str:
    try:
        import pwd

        utente = pwd.getpwuid(os.getuid()).pw_name
    except Exception:
        utente = str(os.getuid())
    return f"Esegui come root: chown -R {utente}:{utente} {DATA_DIR}"


def controlla_permessi() -> list[str]:
    """Cartelle o file di DATA_DIR non scrivibili dall'utente del servizio (es. creati da root)."""
    problemi = []
    for radice, cartelle, files in os.walk(DATA_DIR):
        if Path(radice) in (WORKSPACE_DIR, DATA_DIR / "home_agente"):
            cartelle[:] = []  # workspace e home dell'agente: i file li gestisce l'agente
        for nome in [radice] + [os.path.join(radice, f) for f in files]:
            if not os.access(nome, os.W_OK):
                problemi.append(nome)
        if len(problemi) >= 5:
            break
    if WORKSPACE_DIR.exists() and not os.access(WORKSPACE_DIR, os.W_OK) and str(WORKSPACE_DIR) not in problemi:
        problemi.append(str(WORKSPACE_DIR))
    return problemi


def prepara_cartelle() -> None:
    """Crea le cartelle dati all'avvio del servizio (non all'import: un '--check' eseguito come root
    creerebbe cartelle di proprietà di root, non scrivibili dall'utente del servizio)."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
