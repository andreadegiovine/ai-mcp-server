"""
Eventi del bridge Echo (ai-echo-dot-bridge): il bridge li manda a POST /echo/events (la sua EVENT_WEBHOOK).

Un evento per richiesta, in JSON, senza ripetizioni se il server non risponde: gli eventi possono perdersi o
arrivare in ritardo o doppi. Chi li gestisce quindi non si fida dell'evento da solo ma controlla lo stato vero
(vedi LettoreMusicale.evento in tools/musica.py). La risposta (204) parte subito, il lavoro si fa dopo.

Per gestire un evento nuovo basta una funzione, qui o in un modulo di tools/:

    @gestore(("music", "finished"), ("music", "error"))
    async def _musica(evento: dict) -> None: ...

La chiave è (type, event), oppure (entity, event) per gli eventi dei dispositivi (type "event" con entity).
"*" al posto dell'evento vale per tutti quelli che non hanno un gestore proprio. Un evento senza gestore è
accettato e ignorato, con una riga nel log.
"""

import asyncio
import hmac
import ipaddress
import json
import traceback
from collections.abc import Awaitable, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from nucleo.configurazione import env_str, logger
from nucleo.server import mcp

PERCORSO_EVENTI = "/echo/events"
# Il bridge non può mandare intestazioni: il token viaggia nell'indirizzo (?token=...). Vuoto = nessun token, ma
# solo dalla rete interna
ECHO_EVENTI_TOKEN = env_str("ECHO_EVENTI_TOKEN")
MAX_BYTE = 64 * 1024
MAX_IN_CORSO = 50  # eventi in elaborazione insieme: oltre, si rifiutano

# Senza token: intestazioni di chi arriva da un proxy (es. nginx aperto su internet, che si presenta con il suo
# indirizzo interno) o da una pagina web aperta nel browser (Origin). Il bridge non ne manda nessuna
_NON_DIRETTE = ("x-forwarded-for", "x-real-ip", "forwarded", "via", "origin")

Gestore = Callable[[dict], Awaitable[None]]
_GESTORI: dict[tuple[str, str], Gestore] = {}
_in_corso: set[asyncio.Task] = set()


def gestore(*chiavi: tuple[str, str]) -> Callable[[Gestore], Gestore]:
    """Registra una funzione per uno o più eventi: (type, event) o (entity, event)."""

    def deco(fn: Gestore) -> Gestore:
        for chiave in chiavi:
            _GESTORI[chiave] = fn
        return fn

    return deco


def _testo(valore, massimo: int = 60) -> str:
    """Un valore ricevuto da fuori, su una riga sola e breve: per i log."""
    return " ".join(str(valore if valore is not None else "").split())[:massimo]


def nome_echo(evento: dict) -> str:
    return _testo(evento.get("echo"))


async def _elabora(evento: dict) -> None:
    tipo, nome = _testo(evento.get("type")), _testo(evento.get("event"))
    if tipo == "event" and evento.get("entity"):
        tipo = _testo(evento["entity"])
    fn = _GESTORI.get((tipo, nome)) or _GESTORI.get((tipo, "*"))
    if fn is None:
        # solo i nomi, mai il contenuto: può esserci il testo di una richiesta
        dettagli = " ".join(x for x in (tipo, nome, _testo(evento.get("service"))) if x) or "senza tipo"
        logger.info(f"[eventi] {nome_echo(evento) or 'Echo'}: evento senza gestore, ignorato ({dettagli})")
        return
    try:
        await fn(evento)
    except Exception as e:
        logger.error(f"[eventi] errore nel gestire {tipo}/{nome}: {e}\n{traceback.format_exc()}")


def _rete_interna(request: Request) -> bool:
    """True se la richiesta arriva direttamente da un indirizzo della rete interna."""
    if any(h in request.headers for h in _NON_DIRETTE):
        return False
    try:
        ip = ipaddress.ip_address(request.client.host if request.client else "")
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_private or ip.is_loopback or ip.is_link_local


def _errore(codice: int, messaggio: str) -> Response:
    return JSONResponse({"error": messaggio}, status_code=codice)


@mcp.custom_route(PERCORSO_EVENTI, methods=["POST"])
async def ricevi(request: Request) -> Response:
    if ECHO_EVENTI_TOKEN:
        fornito = request.query_params.get("token", "")
        if not hmac.compare_digest(fornito.encode(), ECHO_EVENTI_TOKEN.encode()):
            return _errore(401, "unauthorized")
    elif not _rete_interna(request):
        return _errore(403, "forbidden")
    corpo = b""
    async for pezzo in request.stream():
        corpo += pezzo
        if len(corpo) > MAX_BYTE:
            return _errore(413, "evento troppo grande")
    try:
        evento = json.loads(corpo)
    except (ValueError, RecursionError):
        return _errore(400, "JSON non valido")
    if not isinstance(evento, dict):
        return _errore(400, "serve un oggetto JSON")
    if len(_in_corso) >= MAX_IN_CORSO:
        logger.warning("[eventi] troppi eventi in elaborazione: scartato")
        return _errore(503, "troppi eventi")
    task = asyncio.get_running_loop().create_task(_elabora(evento))
    _in_corso.add(task)
    task.add_done_callback(_in_corso.discard)
    return Response(status_code=204)


def ferma() -> None:
    """All'arresto del server: interrompe gli eventi ancora in elaborazione."""
    for task in list(_in_corso):
        task.cancel()


def descrizione() -> str:
    """Come è protetto l'endpoint (per il log di avvio e --check), senza mai il token."""
    return f"{PERCORSO_EVENTI}, " + ("con token" if ECHO_EVENTI_TOKEN else "senza token, solo dalla rete interna")


# ----------------------------------------------------------------------------- allarmi, pulsanti e wake word
SUONI_ALLARME = {"smoke_or_co_alarm": "allarme fumo o monossido di carbonio", "glass_break": "vetro rotto"}


async def segnala_allarme(echo: str, suono: str) -> None:
    """Un Echo ha sentito un suono d'allarme. Per ora solo una riga nel log.

    PUNTO DI AGGANCIO: per avvisare qualcuno, qui va la chiamata alla notifica (telefono, WhatsApp, annuncio)."""
    logger.warning(f"[eventi] ALLARME su {echo or 'Echo'}: {SUONI_ALLARME.get(suono, suono)}")


@gestore(*(("sound", suono) for suono in SUONI_ALLARME))
async def _allarme(evento: dict) -> None:
    await segnala_allarme(nome_echo(evento), _testo(evento.get("event")))


@gestore(("button", "*"), ("wake_word", "*"))
async def _solo_debug(evento: dict) -> None:
    logger.debug(f"[eventi] {nome_echo(evento)}: {_testo(evento.get('entity'))} {_testo(evento.get('event'))}")
