"""Stato dei servizi da cui dipende il server (bridge Echo, Home Assistant, browser), per /health e per --check.

/health risponde senza chiave: qui si dice solo se un servizio funziona, mai indirizzi, errori interni o segreti.
"""

import asyncio
import importlib.metadata
import time
from datetime import date

import httpx

from nucleo import echo_bridge
from nucleo.browser import BROWSER, PLAYWRIGHT_DISPONIBILE
from nucleo.configurazione import logger
from nucleo.server import FUNZIONALITA

VALIDITA = 30  # secondi: chi interroga /health di continuo non moltiplica le richieste agli altri servizi
TEMPO_MASSIMO = 5
YTDLP_VECCHIO_GIORNI = 45

_ultimo: tuple[float, dict[str, str]] | None = None
_blocco = asyncio.Lock()


async def _bridge() -> str:
    try:
        await echo_bridge.richiesta("/api/echos", timeout=TEMPO_MASSIMO, metodo="GET")
    except echo_bridge.BridgeError as e:
        return "token rifiutato" if "token" in str(e) else "non raggiungibile"
    return "ok"


async def _home_assistant() -> str:
    from tools import home_assistant as ha

    try:
        async with httpx.AsyncClient(timeout=TEMPO_MASSIMO, trust_env=False, verify=ha.HASS_VERIFY_SSL) as http:
            r = await http.get(f"{ha.HASS_URL}/api/", headers={"Authorization": f"Bearer {ha.HASS_TOKEN}"})
    except httpx.HTTPError:
        return "non raggiungibile"
    if r.status_code in (401, 403):
        return "token rifiutato"
    return "ok" if r.status_code < 400 else f"errore HTTP {r.status_code}"


async def _browser() -> str:
    return await BROWSER.stato()


async def servizi() -> dict[str, str]:
    """{servizio: 'ok' oppure il problema} per i servizi configurati."""
    global _ultimo
    async with _blocco:
        if _ultimo is not None and time.monotonic() - _ultimo[0] < VALIDITA:
            return _ultimo[1]
        prove = {}
        if echo_bridge.attivo():
            prove["bridge_echo"] = _bridge()
        if FUNZIONALITA.get("hass"):
            prove["home_assistant"] = _home_assistant()
        if PLAYWRIGHT_DISPONIBILE:
            prove["browser"] = _browser()
        esiti = await asyncio.gather(
            *(asyncio.wait_for(p, TEMPO_MASSIMO + 2) for p in prove.values()), return_exceptions=True
        )
        stato = {}
        for nome, esito in zip(prove, esiti, strict=True):
            if isinstance(esito, Exception):
                logger.warning(f"[health] {nome}: {type(esito).__name__}: {esito}")
                esito = "non risponde" if isinstance(esito, TimeoutError) else "errore"
            stato[nome] = esito
        _ultimo = (time.monotonic(), stato)
        return stato


def versione_ytdlp() -> tuple[str, int]:
    """(versione di yt-dlp, giorni passati dalla sua pubblicazione); ('', 0) se non si sa."""
    try:
        v = importlib.metadata.version("yt-dlp")
        anno, mese, giorno = (int(x) for x in v.split(".")[:3])
        return v, (date.today() - date(anno, mese, giorno)).days
    except (importlib.metadata.PackageNotFoundError, ValueError):
        return "", 0


def avviso_ytdlp() -> str:
    versione, giorni = versione_ytdlp()
    if giorni <= YTDLP_VECCHIO_GIORNI:
        return ""
    return (
        f"yt-dlp {versione} ha {giorni} giorni: YouTube cambia spesso e la musica potrebbe smettere di funzionare. "
        "Aggiornalo con: /opt/mcp-server/venv/bin/pip install -U yt-dlp && systemctl restart mcp-server"
    )
