"""Strumento: annuncio a voce su uno o tutti gli Echo (bridge /api/announce)."""

import contextlib

from nucleo import echo_bridge
from nucleo.configurazione import env_bool
from nucleo.server import FUNZIONALITA, UserError, tool
from nucleo.utilita import normalizza

FUNZIONALITA["annunci"] = env_bool("ENABLE_ANNOUNCE", True) and echo_bridge.attivo()

_TUTTI = {"tutti", "tutte", "all", "ovunque", "tutta la casa", "in tutta la casa", "tutti gli echo", "casa"}


async def risolvi_destinazione(echo: str) -> str:
    """Nome dell'Echo per il bridge: 'all' per tutti, '' per quello dell'ultima richiesta vocale."""
    n = normalizza(echo)
    if n in _TUTTI:
        return "all"
    if not n or n in echo_bridge.PAROLE_ECHO:
        return echo_bridge.echo_predefinito()
    try:
        nome = await echo_bridge.trova_echo(n)
        if nome is None:
            disponibili = ", ".join(e.get("name", "") for e in await echo_bridge.elenco_echo())
            raise UserError(f"Nessun Echo corrisponde a '{echo}'. Disponibili: {disponibili or 'nessuno'}")
    except echo_bridge.BridgeError as e:
        raise UserError(str(e)) from e
    return nome


@tool(
    "annuncia",
    title="Annuncio sugli Echo",
    description=(
        "Fa dire una frase ad alta voce a un Echo (es. 'dì in cucina che la cena è pronta', 'annuncia a tutti "
        "che usciamo'). echo: nome dell'Echo o della stanza, 'tutti' per tutta la casa, vuoto per l'Echo che ha "
        "ricevuto l'ultima richiesta vocale. Scrivi il testo come va pronunciato. Se un Echo non può parlare "
        "(es. 'non disturbare') lascia una notifica."
    ),
    annunci=[
        "Faccio l'annuncio…",
        "Lo dico sull'Echo…",
        "Mando l'annuncio…",
        "Avviso in casa…",
    ],
    group="annunci",
)
async def annuncia(testo: str, echo: str = "") -> str:
    testo = (testo or "").strip()
    if not testo:
        raise UserError("Indica il testo da annunciare.")
    if len(testo) > 600:
        raise UserError("Testo troppo lungo per un annuncio (max 600 caratteri).")
    destinazione = await risolvi_destinazione(echo)
    try:
        r = await echo_bridge.richiesta("/api/announce", {"text": testo, "echo": destinazione}, timeout=150)
    except echo_bridge.BridgeError as e:
        raise UserError(str(e)) from e
    risultati = r.get("results") if isinstance(r.get("results"), list) else [{**r, "echo": r.get("echo")}]
    detti = [x.get("echo") or "Echo" for x in risultati if x.get("played")]
    muti = [x.get("echo") or "Echo" for x in risultati if not x.get("played")]
    if muti and echo_bridge.ECHO_NOTIFICA_SE_NON_DETTO:
        with contextlib.suppress(echo_bridge.BridgeError):
            await echo_bridge.richiesta(
                "/api/notify", {"action": "add", "text": testo, "source": "mcp-server", "echo": destinazione}
            )
    if detti and not muti:
        return f"Annuncio fatto ({', '.join(detti)})."
    if detti:
        return f"Annuncio fatto su {', '.join(detti)}; non detto su {', '.join(muti)} (lasciata una notifica)."
    return "L'annuncio non è stato pronunciato (forse 'non disturbare'): ho lasciato una notifica."
