"""Strumento: annuncio a voce su uno o tutti gli Echo (bridge /api/announce)."""

from nucleo import echo_bridge
from nucleo.configurazione import env_bool, logger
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
    if not muti:
        return f"Annuncio fatto ({', '.join(detti)})."
    notifica = False
    if echo_bridge.ECHO_NOTIFICA_SE_NON_DETTO:
        try:
            await echo_bridge.richiesta(
                "/api/notify", {"action": "add", "text": testo, "source": "mcp-server", "echo": destinazione}
            )
            notifica = True
        except echo_bridge.BridgeError as e:
            logger.warning(f"[echo] notifica non lasciata: {e}")
    errori = {str(x["error"])[:150] for x in risultati if not x.get("played") and x.get("error")}
    motivo = "; ".join(sorted(errori)) or "forse 'non disturbare'"
    if detti:
        coda = "lasciata una notifica" if notifica else "nessuna notifica lasciata"
        return f"Annuncio fatto su {', '.join(detti)}; non detto su {', '.join(muti)} ({motivo}; {coda})."
    esito = "ho lasciato una notifica." if notifica else "e non è stato possibile lasciare una notifica."
    return f"L'annuncio non è stato pronunciato ({motivo}): {esito}"
