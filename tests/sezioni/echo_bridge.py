"""Test end-to-end: area echo_bridge."""

from comune import (
    asyncio,
    check,
    mocks,
    sezione,
    testo,
)


async def esegui(k):
    call = k.call
    # --- Bridge Echo: timer e sveglie nativi, annunci, musica, avvisi dei processi ---
    sezione("echo_bridge")
    B = mocks.BRIDGE
    avviati = [c[1] for c in B["calls"] if c[0] == "timers" and c[1].get("action") == "start"]
    check(
        "timer registrati sull'Echo (pasta 2 s, arrosto 90 min)",
        [(a["name"], a["seconds"]) for a in avviati[:1]] == [("pasta", 2)]
        and any(a["name"] == "arrosto" and 5390 <= a["seconds"] <= 5400 for a in avviati),
        avviati,
    )
    sveglie = [c[1] for c in B["calls"] if c[0] == "alarms" and c[1].get("action") == "set"]
    check(
        "sveglia registrata sull'Echo con ora e data",
        sveglie and sveglie[0]["time"] == "07:30" and len(sveglie[0]["date"]) == 10,
        sveglie,
    )
    annullati = [c[1]["name"] for c in B["calls"] if c[0] in ("timers", "alarms") and c[1].get("action") == "cancel"]
    check(
        "annullamento propagato all'Echo",
        len(annullati) == 2 and all(t["name"] == "pasta" for t in B["timers"]),
        (annullati, B["timers"]),
    )
    check("timer suonato sull'Echo: nessun annuncio doppio", not B["announces"], B["announces"])
    t = testo(await call("timer_imposta", orario="07:00", giorni="feriali", etichetta="Lavoro"))
    check("sveglia ricorrente sull'Echo", "ricorrente" in t and "feriali" in t and "Echo Cucina" in t, t)
    t = testo(await call("timer_gestisci"))
    check("lista con sveglie ricorrenti dell'Echo", "Sugli Echo" in t and "Lavoro" in t and "feriali" in t, t)
    t = testo(await call("timer_gestisci", azione="annulla", id_o_etichetta="lavoro"))
    check("annulla sveglia ricorrente dell'Echo", "Annullati" in t and not B["alarms"], t)
    # sincronizzazione con il bridge: l'Echo fa fede
    t = testo(await call("timer_imposta", durata="20m", etichetta="forno"))
    B["timers"] = [x for x in B["timers"] if x["name"] != "forno"]  # annullato a voce sull'Echo
    t = testo(await call("timer_gestisci"))
    check(
        "timer annullato direttamente sull'Echo: tolto anche dal server",
        "Annullati direttamente sull'Echo: forno" in t and "«forno»" not in t.split("Annullati")[0],
        t,
    )
    B["timers"].append({"id": "t-voce", "name": "tè", "total_seconds": 300, "seconds_left": 240, "active": True})
    t = testo(await call("timer_gestisci"))
    check("timer creato fuori dal server ma presente sull'Echo: elencato", "«tè» sull'Echo" in t, t)
    t = testo(await call("timer_gestisci", azione="annulla", id_o_etichetta="tè"))
    check(
        "timer presente solo sull'Echo: annullabile per nome",
        "tè" in t and not any(x["name"] == "tè" for x in B["timers"]),
        (t, B["timers"]),
    )
    B["dnd"] = True
    t = testo(await call("timer_imposta", durata="1s", etichetta="uova", echo="Echo Bagno"))
    check("Echo sconosciuto: timer locale con nota", "non registrato sull'Echo" in t, t)
    await asyncio.sleep(2.5)
    check(
        "scadenza annunciata e, con 'non disturbare', lasciata come notifica",
        any("uova" in a["text"] for a in B["announces"]) and any("uova" in n["text"] for n in B["notifies"]),
        (B["announces"], B["notifies"]),
    )
    B["dnd"] = False
