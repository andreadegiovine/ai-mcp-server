"""Test end-to-end: area musica."""

from comune import (
    asyncio,
    check,
    mocks,
    sezione,
    testo,
)


async def esegui(k):
    call = k.call
    # --- Musica sull'Echo (bridge) ---
    sezione("musica")
    B = mocks.BRIDGE
    t = testo(await call("musica_riproduci", richiesta="queen"))
    check("musica sull'Echo dell'ultima richiesta", "Echo Cucina" in t, t)
    play = [c[1] for c in B["calls"] if c[0] == "music" and c[1].get("action") == "play"]
    check(
        "play con URL diretto, header e titolo",
        play
        and play[-1]["url"] == "http://cdn.example/AAAAAAAAAAA.m4a"
        and play[-1]["headers"] == {"User-Agent": "yt"}
        and play[-1]["title"] == "Bohemian Rhapsody di Queen",
        play[-1:],
    )
    await asyncio.sleep(2.5)
    t = testo(await call("musica_controlla"))
    check(
        "stato: in riproduzione, coda di brani simili senza ripetizioni",
        "in riproduzione" in t and "Simile B" in t and "Simile A" not in t,
        t,
    )
    await asyncio.sleep(7)  # il bridge finto finisce il brano dopo 5 s
    play = [c[1] for c in B["calls"] if c[0] == "music" and c[1].get("action") == "play"]
    check(
        "brano successivo all'idle, sullo stesso Echo",
        play[-1]["url"] == "http://cdn.example/BBBBBBBBBBB.m4a" and play[-1]["echo"] == "Echo Cucina",
        play[-1:],
    )
    t = testo(await call("musica_controlla", azione="volume", valore=20))
    vol = [c[1] for c in B["calls"] if c[0] == "set_volume"]
    check("volume dell'Echo via MCP set_volume", "40% → 20%" in t and vol and vol[-1]["level"] == 20, (t, vol))
    t = testo(await call("musica_controlla", azione="abbassa_volume"))
    check("abbassa volume", "20% → 10%" in t, t)
    t = testo(await call("musica_controlla", azione="spegni_tra", valore=30))
    check("spegnimento programmato", "30 min" in t and B["sleep"] == 30, (t, B["sleep"]))
    t = testo(await call("musica_controlla"))
    check("stato musica Echo", "Echo Cucina" in t and "spegnimento tra" in t, t)
    t = testo(await call("musica_controlla", azione="accoda", richiesta="altro"))
    check("aggiungi in coda", "prossimo" in t, t)
    t = testo(await call("musica_controlla", azione="successivo"))
    check("salta al brano in coda", "Bohemian" in t, t)
    await call("musica_controlla", azione="pausa")
    check("pausa sull'Echo", B["music"]["state"] == "paused", B["music"])
    await asyncio.sleep(3)
    check("in pausa niente avanzamento", B["music"]["url"].endswith("AAAAAAAAAAA.m4a"), B["music"])
    t = testo(await call("musica_controlla", azione="stop"))
    check("stop sull'Echo", "interrotta" in t and B["music"]["state"] == "idle", t)
    t = testo(await call("musica_riproduci", richiesta="queen", echo="camera", simili=False))
    check("musica su un Echo per nome", "Echo Camera" in t, t)
    await call("musica_controlla", azione="stop")
    t = testo(await call("musica_riproduci", richiesta="x", echo="bagno"))
    check("Echo inesistente", "Nessun Echo" in t and "Echo Cucina" in t, t)
