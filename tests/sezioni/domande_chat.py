"""Test end-to-end: area domande_utente."""

from comune import (
    check,
    sezione,
    testo,
)


async def esegui(k):
    call, tools = k.call, k.tools
    # --- domande all'utente (modalità conversazionale) ---
    sezione("domande_utente")
    check(
        "chiedi_all_utente: ctx non esposto nello schema",
        "ctx" not in tools["chiedi_all_utente"].inputSchema["properties"],
        tools["chiedi_all_utente"].inputSchema,
    )
    t = testo(
        await call(
            "chiedi_all_utente",
            domanda="Quale versione vuoi ascoltare?",
            opzioni="Originale | Live 1985 | Remaster",
        )
    )
    check(
        "chiedi_all_utente: opzioni da testo con | e frase pronta",
        "Quale versione vuoi ascoltare: Originale, Live 1985 oppure Remaster? Oppure dimmi tu cosa preferisci." in t
        and "Originale | Live 1985 | Remaster" in t
        and "risposta libera" in t
        and "aspettare" in t,
        t,
    )
    t = testo(
        await call(
            "chiedi_all_utente",
            domanda="Scegli un numero da 1 a 5:",
            opzioni=["1", "2", "3", "4", "5"],
            risposta_libera=False,
        )
    )
    check(
        "chiedi_all_utente: numeri senza elenco ridondante",
        "Scegli un numero da 1 a 5: 1, 2, 3, 4 oppure 5?" in t
        and "1. 1" not in t
        and "solo tra queste" in t
        and "solo in italiano" in t,
        t,
    )
    t = testo(
        await call(
            "chiedi_all_utente",
            domanda="Quali stanze?",
            opzioni="Cucina|Bagno",
            scelta_multipla=True,
            risposta_libera=False,
        )
    )
    check(
        "chiedi_all_utente: scelta multipla a voce",
        "Quali stanze: Cucina e Bagno? Puoi sceglierne anche più di una." in t,
        t,
    )
    t = testo(
        await call("chiedi_all_utente", domanda="Accendo tutte le luci?", opzioni=["Sì", "No"], risposta_libera=False)
    )
    check(
        "chiedi_all_utente: opzioni come lista, solo scelte",
        "Accendo tutte le luci: Sì oppure No?" in t and "solo tra queste" in t,
        t,
    )
    t = testo(await call("chiedi_all_utente", domanda="Come si chiama il tuo gatto?"))
    check(
        "chiedi_all_utente: domanda aperta",
        "Risposte valide" not in t and "Come si chiama il tuo gatto?" in t,
        t,
    )
    t = testo(await call("chiedi_all_utente", domanda="  "))
    check("chiedi_all_utente: domanda vuota", "vuota" in t, t)
