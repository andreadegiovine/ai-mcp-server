"""Test end-to-end: annunci sugli Echo e radio."""

from comune import (
    check,
    mocks,
    sezione,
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
