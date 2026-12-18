"""Strumenti: memoria permanente delle informazioni sull'utente.

Le voci più recenti vengono anche aggiunte alle istruzioni del server (MEMORIA_NELLE_ISTRUZIONI caratteri), così
un client che le trasmette al modello le ha già all'inizio della conversazione, senza leggere tutta la memoria.
"""

import secrets
from typing import Literal

from nucleo.configurazione import DATA_DIR, env_int
from nucleo.server import ISTRUZIONI, UserError, mcp, tool
from nucleo.utilita import JsonStore, normalizza, now

MEMORIA = JsonStore(DATA_DIR / "memoria.json", [])
MEMORIA_MAX_RISULTATI = env_int("MEMORIA_MAX_RISULTATI", 20)
MEMORIA_NELLE_ISTRUZIONI = env_int("MEMORIA_NELLE_ISTRUZIONI", 1500)


def aggiorna_istruzioni() -> None:
    """Aggiunge alle istruzioni del server le voci di memoria più recenti (per le nuove sessioni)."""
    testo = ISTRUZIONI
    if MEMORIA_NELLE_ISTRUZIONI > 0:
        righe, totale = [], 0
        for m in reversed(MEMORIA.load()):
            riga = f"- {m['testo']}"
            if totale + len(riga) > MEMORIA_NELLE_ISTRUZIONI:
                break
            righe.append(riga)
            totale += len(riga) + 1
        if righe:
            testo += "\n\nCose che sai già sull'utente (dalla memoria; per il resto usa lo strumento memoria):\n"
            testo += "\n".join(reversed(righe))
    mcp._mcp_server.instructions = testo


def _pertinenza(voce: dict, parole: list[str]) -> int:
    testo = normalizza(voce["testo"] + " " + voce["categoria"])
    return sum(1 for p in parole if p in testo)


def _salva(testo: str, categoria: str) -> str:
    testo = testo.strip()
    if not testo:
        raise UserError("Indica il testo da ricordare.")
    if len(testo) > 2000:
        raise UserError("Testo troppo lungo (max 2000 caratteri).")
    dati = MEMORIA.load()
    for m in dati:
        if normalizza(m["testo"]) == normalizza(testo):
            return f"Già presente in memoria (id {m['id']})."
    voce = {
        "id": secrets.token_hex(3),
        "testo": testo,
        "categoria": categoria.strip().lower() or "generale",
        "creato": now().isoformat(timespec="seconds"),
    }
    dati.append(voce)
    MEMORIA.save(dati)
    aggiorna_istruzioni()
    return f"Salvato in memoria (id {voce['id']}, categoria {voce['categoria']})."


def _cerca(testo: str) -> str:
    dati = MEMORIA.load()
    totale = len(dati)
    parole = normalizza(testo).split()
    if parole:
        punteggi = [(_pertinenza(m, parole), i, m) for i, m in enumerate(dati)]
        dati = [m for p, _, m in sorted(punteggi, key=lambda x: (-x[0], -x[1])) if p > 0]
    else:
        dati = list(reversed(dati))  # le più recenti prima
    if not dati:
        return "Nessuna informazione in memoria" + (f" per '{testo}'." if testo.strip() else ".")
    mostrati = dati[:MEMORIA_MAX_RISULTATI]
    righe = [f"[{m['id']}] ({m['categoria']}) {m['testo']}" for m in mostrati]
    if parole:
        intestazione = f"{len(dati)} voci pertinenti su {totale} (le più pertinenti prima):"
    else:
        intestazione = f"{totale} voci in memoria (le più recenti prima):"
    if len(dati) > len(mostrati):
        righe.append(f"(altre {len(dati) - len(mostrati)}: cerca con parole più precise)")
    return intestazione + "\n" + "\n".join(righe)


def _elimina(id_voce: str) -> str:
    dati = MEMORIA.load()
    nuovi = [m for m in dati if m["id"] != id_voce.strip()]
    if len(nuovi) == len(dati):
        raise UserError(f"Nessuna voce con id '{id_voce}' (cercala prima con azione='cerca').")
    MEMORIA.save(nuovi)
    aggiorna_istruzioni()
    return f"Voce {id_voce} eliminata."


@tool(
    "memoria",
    title="Memoria",
    description=(
        "Memoria permanente sull'utente (preferenze, nomi, abitudini, dati ricorrenti), valida in tutte le "
        "conversazioni. azione='salva' con 'testo' breve e autonomo (e 'categoria'); azione='cerca' con parole "
        "chiave in 'testo' (vuoto = le voci più recenti), da usare nelle conversazioni personali; "
        "azione='elimina' con l'id della voce."
    ),
    annunci=[
        "Controllo i miei appunti…",
        "Consulto la memoria…",
        "Annoto nella memoria…",
        "Vedo cosa ricordo…",
        "Aggiorno i miei appunti…",
    ],
)
async def memoria(
    azione: Literal["salva", "cerca", "elimina"] = "cerca", testo: str = "", categoria: str = "generale", id: str = ""
) -> str:
    if azione == "salva":
        return _salva(testo, categoria)
    if azione == "elimina":
        return _elimina(id or testo)
    return _cerca(testo)


aggiorna_istruzioni()
