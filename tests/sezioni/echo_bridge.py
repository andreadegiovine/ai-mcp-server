"""Test end-to-end: area echo_bridge."""

from comune import (
    DATA,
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
        len(annullati) == 3 and all(t["name"] == "pasta" for t in B["timers"]),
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

    # --- bridge irraggiungibile durante l'annullamento, timer cambiati a voce, archivio rovinato ---
    import time

    import tools.timer as t_timer
    from nucleo.utilita import JsonStore

    await call("timer_imposta", orario="domani 7:00", etichetta="treno")
    url, t_timer.echo_bridge.ECHO_BRIDGE_URL = t_timer.echo_bridge.ECHO_BRIDGE_URL, "http://127.0.0.1:1"
    t = testo(await call("timer_gestisci", azione="annulla", id_o_etichetta="treno"))
    t_timer.echo_bridge.ECHO_BRIDGE_URL = url
    check(
        "annullamento con il bridge spento: non dice che è annullata",
        "NON annullati" in t and "Annullati:" not in t and any(x["name"] == "treno" for x in B["alarms"]),
        t,
    )
    t = testo(await call("timer_gestisci", azione="annulla", id_o_etichetta="treno"))
    check("annullamento ripetuto con il bridge acceso", "Annullati:" in t and not B["alarms"], (t, B["alarms"]))

    await call("timer_imposta", durata="2s", etichetta="tisana")
    voce = next(x for x in B["timers"] if x["name"] == "tisana")
    voce["_fine"] += 600  # "aggiungi dieci minuti" detto all'Echo
    t = testo(await call("timer_gestisci"))
    check("timer allungato a voce: tempo aggiornato", "«tisana»" in t and "mancano 10 min" in t, t)
    interno = next(x for x in t_timer.TIMER.timer.values() if x["etichetta"] == "tisana")
    interno["fine"] = time.time() - 1  # il server crede che sia finito
    ancora = await t_timer.TIMER._ancora_sull_echo(interno)
    check("timer allungato a voce: non scade prima del tempo", ancora and interno["fine"] > time.time() + 500, interno)
    voce["active"], voce["seconds_left"] = False, 400
    t = testo(await call("timer_gestisci"))
    check("timer in pausa sull'Echo", "in pausa, mancano 6 min 40 s" in t, t)
    await call("timer_gestisci", azione="annulla", id_o_etichetta="tisana")

    altro = t_timer.GestoreTimer()
    altro.store = JsonStore(DATA / "timer_prova.json", {"attivi": [], "scaduti": []})
    buono = {"id": "ab", "tipo": "timer", "etichetta": "x", "durata": 900, "fine": time.time() + 900}
    altro.store.save({"attivi": [{"id": "rotto"}, None, buono], "scaduti": [3]})
    altro.avvia()
    check("archivio dei timer rovinato: restano quelli validi", list(altro.timer) == ["ab"], altro.timer)
    altro.ferma()
