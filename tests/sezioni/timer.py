"""Test end-to-end: area timer."""

from comune import (
    asyncio,
    check,
    sezione,
    testo,
)


async def esegui(k):
    call = k.call
    # --- Timer ---
    sezione("timer")
    t = testo(await call("timer_imposta", durata="2s", etichetta="pasta"))
    check("timer 2s", "pasta" in t, t)
    t = testo(await call("timer_imposta", durata="1h30m", etichetta="arrosto"))
    check("timer 1h30m", "1 h 30 min" in t, t)
    t = testo(await call("timer_imposta", orario="07:30", etichetta="sveglia"))
    check("sveglia 07:30", "Sveglia" in t and "07:30" in t, t)
    t = testo(await call("timer_imposta", durata="boh"))
    check("durata non valida", "non valida" in t, t)
    t = testo(await call("timer_gestisci"))
    check("timer lista (3 attivi)", "attivi: 3" in t, t)
    await asyncio.sleep(3.5)
    t = testo(await call("timer_gestisci", azione="lista"))
    check("timer scaduto", "attivi: 2" in t and "«pasta» scaduto" in t, t)
    t = testo(await call("timer_gestisci", azione="annulla", id_o_etichetta="arrosto"))
    check("timer annulla per etichetta", "arrosto" in t, t)
    t = testo(await call("timer_gestisci", azione="annulla", id_o_etichetta="tutti"))
    check("timer annulla tutti", "Sveglia" in t, t)
