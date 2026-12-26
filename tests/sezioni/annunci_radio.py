"""Test end-to-end: annunci sugli Echo e radio."""

from comune import (
    asyncio,
    check,
    mocks,
    sezione,
    t_musica,
    testo,
)


async def esegui(k):
    call = k.call
    B = mocks.BRIDGE
    sezione("annunci_radio")

    t = testo(await call("annuncia", testo="La cena è pronta", echo="camera"))
    ultimo = B["announces"][-1]
    check(
        "annuncia su un Echo per stanza",
        "Annuncio fatto" in t and ultimo["text"] == "La cena è pronta" and ultimo["echo"] == "Echo Camera",
        (t, ultimo),
    )
    await call("annuncia", testo="Usciamo", echo="tutti")
    check("annuncia a tutti gli Echo", B["announces"][-1]["echo"] == "all", B["announces"][-1])
    t = testo(await call("annuncia", testo="Ciao", echo="garage"))
    check("annuncia: Echo inesistente", "Nessun Echo" in t and "Echo Cucina" in t, t)
    B["dnd"] = True
    n_notifiche = len(B["notifies"])
    t = testo(await call("annuncia", testo="Promemoria"))
    B["dnd"] = False
    check("annuncia con 'non disturbare': lascia una notifica", "notifica" in t and len(B["notifies"]) > n_notifiche, t)

    B["dnd"], B["muto"] = True, "sintesi vocale non raggiungibile"
    t = testo(await call("annuncia", testo="Promemoria"))
    B["dnd"], B["muto"] = False, ""
    check(
        "annuncia: se nemmeno la notifica riesce lo dice, con il motivo del bridge",
        "ho lasciato" not in t and "non è stato possibile lasciare una notifica" in t and "sintesi vocale" in t,
        t,
    )

    t = testo(await call("radio", azione="cerca", nome="prova"))
    check("radio: cerca (stazioni italiane prima, senza doppioni)", t.count("Radio Prova (") == 1 and "Jazz" in t, t)
    t = testo(await call("radio", nome="prova", echo="cucina"))
    play = [c[1] for c in B["calls"] if c[0] == "music" and c[1].get("action") == "play"][-1]
    check(
        "radio: flusso su indirizzo privato scartato, parte la successiva in diretta",
        "In onda Radio Prova Jazz" in t and play["live"] is True and play["url"].endswith("/flusso-jazz"),
        (t, play),
    )
    check("radio: logo della stazione per gli Echo con schermo", play.get("image", "").endswith("/logo.png"), play)
    await call("radio", nome="logo privato", echo="cucina")
    play = [c[1] for c in B["calls"] if c[0] == "music" and c[1].get("action") == "play"][-1]
    check(
        "radio: logo su indirizzo privato scartato, la radio parte lo stesso",
        play["url"].endswith("/flusso-logo") and "image" not in play,
        play,
    )
    t = testo(await call("radio", azione="stop"))
    check("radio: stop", "spenta" in t and B["music"]["state"] == "idle", t)
    check(
        "radio: frase breve per l'utente",
        "Risposta per l'utente (dilla così, senza aggiungere altro): Radio spenta." in t,
        t,
    )
    t = testo(await call("radio", nome="inesistente"))
    check("radio: stazione non trovata", "Nessuna stazione" in t, t)

    # --- la radio si comanda anche con musica_controlla ---
    L = t_musica.LETTORE

    def avvii():
        return [c[1] for c in B["calls"] if c[0] == "music" and c[1].get("action") == "play"]

    async def controlla(azione, **a):
        return testo(await call("musica_controlla", azione=azione, **a))

    await call("musica_riproduci", richiesta="queen", simili=False)
    await call("radio", nome="prova", echo="cucina")
    url = B["music"]["url"]
    t = await controlla("stato")
    check("radio dopo la musica: lo stato dice la radio", "Radio Prova Jazz" in t and "Bohemian" not in t, t)
    t = await controlla("pausa")
    check("radio: pausa", "in pausa" in t and B["music"]["state"] == "paused", t)
    t = await controlla("riprendi")
    check(
        "radio: riprendi non fa partire il brano di prima",
        B["music"]["state"] == "playing" and B["music"]["url"] == url,
        (t, B["music"]),
    )
    t = await controlla("spegni_tra", valore=30)
    check("radio: spegni_tra", "30 min" in t and B["sleep"] == 30, t)
    B["sleep"] = None
    attese, t_musica.ATTESE_DIRETTA = t_musica.ATTESE_DIRETTA, (0, 0)
    n = len(avvii())
    B["music"].update(state="idle", reason="error")
    await asyncio.sleep(3)
    check(
        "radio: se il flusso cade riparte da sola",
        len(avvii()) == n + 1 and avvii()[-1]["url"] == url and avvii()[-1]["live"] is True,
        avvii()[n:],
    )
    t = await controlla("stop")
    await asyncio.sleep(2.5)
    check(
        "radio: stop, e non riparte",
        "fermata" in t and B["music"]["state"] == "idle" and L.diretta is None and len(avvii()) == n + 1,
        (t, B["music"], avvii()[n:]),
    )
    t = await controlla("stato")
    check("radio spenta: stato", "Non sta suonando niente" in t, t)
    await call("radio", nome="prova", echo="cucina")
    n = len(avvii())
    B["music"].update(state="idle", reason="error")
    B["guasti"] = {url}
    await asyncio.sleep(8)
    check(
        "radio che non riparte più: dopo qualche tentativo ci si ferma",
        L.diretta is None and len(avvii()) == n + 2,
        avvii()[n:],
    )
    B["guasti"] = set()
    t_musica.ATTESE_DIRETTA = attese
    L.backend, L.coda, L.indice = None, [], -1
    B["music"].update(
        state="playing", url="http://altro.example/x.mp3", title="Volare", start=__import__("time").time()
    )
    t = await controlla("successivo")
    check("musica di altri: 'successivo' spiega che non c'è una coda", "Volare" in t and "coda" in t, t)
    t = await controlla("stop")
    check(
        "dopo un riavvio del server: stop ferma la musica in corso", B["music"]["state"] == "idle" and "fermata" in t, t
    )
