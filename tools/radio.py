"""Strumento: radio in streaming sugli Echo (stazioni da radio-browser.info, riproduzione con il bridge)."""

import asyncio
from typing import Literal

import httpx
from mcp.server.fastmcp import Context

from nucleo import echo_bridge
from nucleo.avanzamento import avanza
from nucleo.configurazione import env_bool, env_str
from nucleo.rete import url_consentito
from nucleo.server import FUNZIONALITA, UserError, tool

# Directory pubblica e gratuita delle radio (https://www.radio-browser.info): qualsiasi suo server va bene
RADIO_BROWSER_URL = env_str("RADIO_BROWSER_URL", "https://de1.api.radio-browser.info").rstrip("/")
RADIO_PAESE = env_str("RADIO_PAESE", "IT")  # le stazioni di questo paese vengono proposte per prime
FUNZIONALITA["radio"] = env_bool("ENABLE_RADIO", True) and echo_bridge.attivo()


async def cerca_stazioni(nome: str, n: int = 8) -> list[dict]:
    parametri = {"name": nome, "limit": 30, "hidebroken": "true", "order": "clickcount", "reverse": "true"}
    try:
        async with httpx.AsyncClient(timeout=12, headers={"User-Agent": "mcp-server/1.0"}) as http:
            r = await http.get(f"{RADIO_BROWSER_URL}/json/stations/search", params=parametri)
            r.raise_for_status()
            stazioni = r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise UserError(f"Elenco delle radio non raggiungibile: {type(e).__name__}") from e
    visti, risultato = set(), []
    # prima le stazioni del paese configurato, poi le altre; niente doppioni con lo stesso nome
    for s in sorted(stazioni, key=lambda s: s.get("countrycode") != RADIO_PAESE):
        chiave = (s.get("name") or "").strip().lower()
        if s.get("url_resolved") and chiave and chiave not in visti:
            visti.add(chiave)
            risultato.append(s)
    return risultato[:n]


def _descr(s: dict) -> str:
    extra = " · ".join(x for x in (s.get("country"), (s.get("tags") or "")[:40]) if x)
    return f"{s['name'].strip()}" + (f" ({extra})" if extra else "")


@tool(
    "radio",
    title="Radio",
    description=(
        "Radio in diretta sugli Echo. azione='ascolta' con 'nome' della stazione (es. 'Radio Deejay', 'RTL "
        "102.5', 'radio jazz') la fa partire; 'cerca' elenca le stazioni trovate; 'stop' la ferma. echo: nome "
        "dell'Echo o della stanza, vuoto per l'Echo dell'ultima richiesta vocale. Per pausa e volume vale "
        "anche musica_controlla."
    ),
    group="radio",
    annunci=[
        "Cerco la radio…",
        "Sintonizzo la radio…",
        "Accendo la radio…",
        "Cerco la stazione…",
    ],
    avanzamento="Preparo la radio…",
)
async def radio(
    azione: Literal["ascolta", "cerca", "stop"] = "ascolta", nome: str = "", echo: str = "", ctx: Context | None = None
) -> str:
    from tools.annunci import risolvi_destinazione
    from tools.musica import LETTORE, rispondi

    destinazione = await risolvi_destinazione(echo)
    if destinazione == "all":
        raise UserError("La radio si ascolta su un Echo alla volta: indica quale.")
    if azione == "stop":
        LETTORE.attivo = False
        try:
            await echo_bridge.richiesta("/api/music", {"action": "stop", "echo": destinazione})
        except echo_bridge.BridgeError as e:
            raise UserError(str(e)) from e
        return rispondi("Radio spenta.", "Radio spenta.")
    if not nome.strip():
        raise UserError("Indica il nome della stazione.")
    avanza("Cerco la stazione")
    stazioni = await cerca_stazioni(nome.strip())
    if not stazioni:
        raise UserError(f"Nessuna stazione trovata per '{nome}'.")
    if azione == "cerca":
        return f"Stazioni per '{nome}':\n" + "\n".join(f"{i}. {_descr(s)}" for i, s in enumerate(stazioni, 1))
    for s in stazioni[:3]:  # se il flusso della prima non è utilizzabile prova le successive
        url = s["url_resolved"]
        if not url.startswith(("http://", "https://")) or not (await asyncio.to_thread(url_consentito, url))[0]:
            continue
        logo = (s.get("favicon") or "").strip()  # elenco pubblico modificabile da chiunque: stesso controllo del flusso
        if not logo.startswith(("http://", "https://")) or not (await asyncio.to_thread(url_consentito, logo))[0]:
            logo = ""
        LETTORE.attivo = False  # ferma l'avanzamento della coda musicale, se c'era
        avanza("Avvio la radio sull'Echo")
        try:
            r = await echo_bridge.richiesta(
                "/api/music",
                {
                    "action": "play",
                    "url": url,
                    "title": s["name"].strip(),
                    "live": True,
                    "echo": destinazione,
                    **({"image": logo} if logo else {}),
                },
            )
        except echo_bridge.BridgeError as e:
            raise UserError(str(e)) from e
        dove = r.get("echo") or destinazione or "Echo"
        return rispondi(f"In onda {_descr(s)} su {dove}.", f"Ecco {s['name'].strip()}.")
    raise UserError(f"Le stazioni trovate per '{nome}' non hanno un flusso utilizzabile.")
