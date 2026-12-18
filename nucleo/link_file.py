"""
Link HTTP firmati ai file del workspace, per mostrarli nel client (immagini, PDF, documenti).

Il client (es. OpenWebUI nel browser) non può aprire un percorso locale del server: il server pubblica
quindi il file su /file/<token>/<nome>, dove il token contiene il percorso relativo e la scadenza ed è
firmato con HMAC. Il link funziona senza chiave API (un tag <img> non può inviarla), ma non si può
falsificare né modificare per leggere altri file. Il token contiene anche il momento di emissione: revocando
un file (revoca_link) tutti i link creati prima smettono di funzionare.
"""

import base64
import hashlib
import hmac
import mimetypes
import os
import secrets
import time
from pathlib import Path
from urllib.parse import quote

from nucleo.configurazione import DATA_DIR, WORKSPACE_DIR, env_int, env_str, logger
from nucleo.server import UserError, mcp
from nucleo.utilita import JsonStore

# Indirizzo del server nei link. Facoltativo: di norma si usa quello con cui il client ha raggiunto il server
# (preso dalla richiesta). Serve solo se il client usa un indirizzo che il browser non raggiunge (es. un nome
# interno di Docker): in quel caso indica l'indirizzo per il browser, es. http://192.168.1.11:8000
MCP_URL_PUBBLICO = env_str("MCP_URL_PUBBLICO").rstrip("/")
LINK_FILE_GIORNI = env_int("LINK_FILE_GIORNI", 30)
LINK_FILE_SEGRETO = env_str("LINK_FILE_SEGRETO")
PREFISSO_ROTTA = "/file/"

_ESTENSIONI_IMMAGINE = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
# File di testo che i browser scaricherebbero invece di mostrarli (markdown, CSV, codice, log...): serviti come
# testo semplice, così si leggono nel browser. L'HTML resta HTML (vedi _CSP_HTML).
_ESTENSIONI_TESTO = {
    ".md", ".markdown", ".csv", ".tsv", ".log", ".txt", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env",
    ".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".css", ".scss", ".sh", ".bash", ".sql", ".java", ".c", ".h",
    ".cpp", ".hpp", ".go", ".rs", ".rb", ".php", ".kt", ".swift", ".lua", ".r", ".tex", ".srt", ".vtt", ".diff",
    ".patch", ".ics", ".vcf", ".jsonl", ".ndjson",
}  # fmt: skip
# Pagine HTML (es. mock creati dall'agente): gli script girano, ma in una sandbox con origine opaca, quindi senza
# accesso al server che le pubblica (né alle sue rotte né ai suoi dati) e senza localStorage o cookie. Le risorse
# esterne si caricano solo in HTTPS (CDN, font, API pubbliche); niente moduli inviati, niente <base>.
_CSP_HTML = (
    "sandbox allow-scripts allow-modals allow-popups allow-downloads; default-src 'none'; "
    "script-src 'unsafe-inline' 'unsafe-eval' https:; style-src 'unsafe-inline' https:; "
    "img-src data: blob: https:; font-src data: https:; media-src data: blob: https:; connect-src https:; "
    "frame-src https:; form-action 'none'; base-uri 'none'"
)
# Tutto il resto (SVG compresi, che possono contenere script): nessuno script
_CSP_ALTRI = "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; sandbox"
_chiave_cache: bytes | None = None
# percorso relativo -> istante (epoch) prima del quale i link emessi per quel file non valgono più
REVOCHE = JsonStore(DATA_DIR / "link_revocati.json", {})


def _chiave() -> bytes:
    """Chiave di firma: LINK_FILE_SEGRETO oppure una chiave casuale salvata in data/ (resta valida ai riavvii)."""
    global _chiave_cache
    if _chiave_cache is None:
        if LINK_FILE_SEGRETO:
            _chiave_cache = LINK_FILE_SEGRETO.encode()
        else:
            file_chiave = DATA_DIR / ".chiave_link_file"
            if not file_chiave.exists():
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                file_chiave.write_text(secrets.token_hex(32))
                os.chmod(file_chiave, 0o600)
            _chiave_cache = file_chiave.read_text().strip().encode()
    return _chiave_cache


def _b64(dati: bytes) -> str:
    return base64.urlsafe_b64encode(dati).decode().rstrip("=")


def _da_b64(testo: str) -> bytes:
    return base64.urlsafe_b64decode(testo + "=" * (-len(testo) % 4))


def _firma(contenuto: bytes) -> str:
    return _b64(hmac.new(_chiave(), contenuto, hashlib.sha256).digest()[:20])


def url_base(ctx=None) -> str:
    """Indirizzo del server per i link: MCP_URL_PUBBLICO se impostato, altrimenti quello della richiesta MCP."""
    if MCP_URL_PUBBLICO:
        return MCP_URL_PUBBLICO
    try:
        richiesta = ctx.request_context.request
        return str(richiesta.base_url).rstrip("/") if richiesta is not None else ""
    except Exception:
        return ""


def crea_link(percorso: Path, giorni: int | None = None, ctx=None) -> str | None:
    """URL firmato per un file del workspace; None se l'indirizzo del server non è noto."""
    base = url_base(ctx)
    if not base:
        return None
    reale = Path(os.path.realpath(percorso))
    if WORKSPACE_DIR not in reale.parents or not reale.is_file():
        raise UserError(f"Si possono condividere solo file del workspace: {percorso}")
    adesso = time.time()
    scadenza = int(adesso) + int((LINK_FILE_GIORNI if giorni is None else giorni) * 86400)
    emesso = int(adesso * 1000)
    contenuto = f"{reale.relative_to(WORKSPACE_DIR).as_posix()}\n{scadenza}\n{emesso}".encode()
    token = f"{_b64(contenuto)}.{_firma(contenuto)}"
    return f"{base}{PREFISSO_ROTTA}{token}/{quote(reale.name)}"


def revoca_link(percorso: Path) -> None:
    """Invalida tutti i link già creati per un file del workspace (quelli creati dopo funzionano)."""
    reale = Path(os.path.realpath(percorso))
    if WORKSPACE_DIR not in reale.parents:
        raise UserError(f"Si possono revocare solo link a file del workspace: {percorso}")
    revoche = REVOCHE.load()
    limite = time.time() - LINK_FILE_GIORNI * 86400  # revoche più vecchie dei link stessi: non servono più
    revoche = {k: v for k, v in revoche.items() if v / 1000 > limite}
    revoche[reale.relative_to(WORKSPACE_DIR).as_posix()] = int(time.time() * 1000) + 1
    REVOCHE.save(revoche)
    logger.info(f"Link revocati per: {reale.relative_to(WORKSPACE_DIR)}")


def markdown_file(percorso: Path, descrizione: str = "", ctx=None) -> str | None:
    """Markdown per mostrare il file nella chat: immagine per le immagini, link per gli altri file."""
    url = crea_link(percorso, ctx=ctx)
    if not url:
        return None
    testo = (descrizione or percorso.name).replace("[", "(").replace("]", ")")
    return f"![{testo}]({url})" if percorso.suffix.lower() in _ESTENSIONI_IMMAGINE else f"[{testo}]({url})"


def nota_link(percorso: Path, descrizione: str = "", ctx=None) -> str:
    """Frase da aggiungere alla risposta dei tool che producono file."""
    md = markdown_file(percorso, descrizione, ctx)
    if md:
        return f"Per mostrarlo all'utente scrivi nella risposta: {md}"
    return "(Link al file non disponibile: non usare il percorso locale come link, il client non può aprirlo.)"


def _verifica_token(token: str) -> Path:
    try:
        parte, firma = token.split(".", 1)
        contenuto = _da_b64(parte)
    except Exception:
        raise PermissionError("token non valido")
    if not hmac.compare_digest(firma, _firma(contenuto)):
        raise PermissionError("firma non valida")
    parti = contenuto.decode().rsplit("\n", 2)
    if len(parti) == 3 and parti[1].isdigit():
        relativo, scadenza, emesso = parti[0], int(parti[1]), int(parti[2])
    else:  # token creati prima dell'introduzione della revoca
        relativo, scadenza = contenuto.decode().rsplit("\n", 1)
        scadenza, emesso = int(scadenza), 0
    if scadenza < time.time():
        raise TimeoutError("link scaduto")
    if emesso < REVOCHE.load().get(relativo, -1):
        raise PermissionError("link revocato")
    reale = Path(os.path.realpath(WORKSPACE_DIR / relativo))
    if WORKSPACE_DIR not in reale.parents:
        raise PermissionError("percorso fuori dal workspace")
    return reale


@mcp.custom_route(PREFISSO_ROTTA + "{token}/{nome}", methods=["GET", "HEAD"])
async def servi_file(request):
    from starlette.responses import FileResponse, PlainTextResponse

    try:
        percorso = _verifica_token(request.path_params["token"])
    except TimeoutError:
        return PlainTextResponse("Link scaduto", status_code=410)
    except Exception:
        return PlainTextResponse("Link non valido", status_code=403)
    if not percorso.is_file():
        return PlainTextResponse("File non più disponibile", status_code=404)
    if request.path_params["nome"] != percorso.name:  # es. "stile.css" relativo a una pagina: non è questo file
        return PlainTextResponse("File non trovato", status_code=404)
    tipo = mimetypes.guess_type(percorso.name)[0] or "application/octet-stream"
    if percorso.suffix.lower() in _ESTENSIONI_TESTO or (tipo.startswith("text/") and tipo != "text/html"):
        tipo = "text/plain; charset=utf-8"
    logger.info(f"File servito tramite link: {percorso.relative_to(WORKSPACE_DIR)}")
    # "inline": decide il browser, che mostra ciò che sa aprire (immagini, PDF, testo, audio, video, HTML)
    # e scarica il resto (Office, archivi...). Il nome del file resta quello originale anche salvandolo.
    return FileResponse(
        percorso,
        media_type=tipo,
        filename=percorso.name,
        content_disposition_type="inline",
        headers={
            "Cache-Control": "private, max-age=3600",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": _CSP_HTML if tipo == "text/html" else _CSP_ALTRI,
        },
    )
