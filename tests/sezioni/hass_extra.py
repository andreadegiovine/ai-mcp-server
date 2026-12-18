"""Test end-to-end: liste, telecamere, notifiche sul telefono e azioni programmate di Home Assistant."""

import asyncio
from datetime import datetime, timedelta

from comune import (
    DATA,
    check,
    codice,
    mocks,
    patch_ovunque,
    sezione,
    testo,
)

import tools.hass_programmate as t_prog


async def esegui(k):
    call = k.call
    sezione("hass_extra")

    # --- liste (todo) ---
    t = testo(await call("liste"))
    check("liste: legge la lista della spesa", "Latte" in t and "Pane integrale" in t and "2 da fare" in t, t)
    t = testo(await call("liste", azione="aggiungi", elemento="uova, caffè"))
    check("liste: aggiunge più voci", "uova, caffè" in t and len(mocks.TODO) == 4, (t, mocks.TODO))
    t = testo(await call("liste", azione="completa", lista="spesa", elemento="pane"))
    stato_pane = next(v["status"] for v in mocks.TODO if v["summary"] == "Pane integrale")
    check("liste: spunta per nome parziale", "Pane integrale" in t and stato_pane == "completed", (t, mocks.TODO))
    t = testo(await call("liste", azione="rimuovi", elemento="Latte"))
    t2 = testo(await call("liste"))
    check("liste: rimuove", "Tolto «Latte»" in t and "Latte" not in t2 and "uova" in t2, (t, t2))
    t = testo(await call("liste", lista="compiti"))
    check("liste: lista inesistente", "non trovata" in t and "Lista della spesa" in t, t)
    t = testo(await call("liste", azione="elenca"))
    check("liste: elenco delle liste", "todo.lista_della_spesa" in t, t)

    # --- telecamere ---
    t = testo(await call("hass_telecamera", entity_id="camera.giardino"))
    check("telecamera bloccata da HASS_BLOCKED_ENTITIES", "bloccata" in t, t)
    patch_ovunque("HASS_BLOCKED_ENTITIES", [])
    try:
        r = await call("hass_telecamera", entity_id="camera.giardino")
        immagini = [c for c in r.content if c.type == "image"]
        check(
            "telecamera: immagine allegata",
            len(immagini) == 1 and immagini[0].mimeType == "image/jpeg" and "Telecamera giardino" in testo(r),
            testo(r),
        )
        t = testo(await call("hass_telecamera"))
        check("telecamera: elenco", "camera.giardino" in t, t)
        t = testo(await call("hass_telecamera", entity_id="light.cucina"))
        check("telecamera: solo entità camera", "camera." in t and "Indica una telecamera" in t, t)
    finally:
        patch_ovunque("HASS_BLOCKED_ENTITIES", ["camera.*"])

    # --- notifica sul telefono ---
    n0 = len(mocks.CALLS)
    t = testo(await call("notifica_telefono", messaggio="Ricordati il latte", titolo="Spesa"))
    ultima = mocks.CALLS[-1] if len(mocks.CALLS) > n0 else None
    check(
        "notifica_telefono: servizio notify configurato",
        "inviata" in t and ultima == ("notify", "mobile_app_test", {"message": "Ricordati il latte", "title": "Spesa"}),
        (t, ultima),
    )
    check("notifica_telefono: registrata negli invii", "NOTIFICA telefono" in (DATA / "invii.log").read_text())

    # --- azioni programmate ---
    t = testo(
        await call(
            "hass_programma", dominio="light", servizio="turn_on", entity_id="light.cucina", quando="tra 6 secondi"
        )
    )
    check("programma: azione normale programmata subito", "Programmata" in t and "light.cucina" in t, t)
    n0 = len(mocks.CALLS)
    await asyncio.sleep(7)
    eseguite = [c for c in mocks.CALLS[n0:] if c[:2] == ("light", "turn_on")]
    t = testo(await call("hass_programma", azione="lista"))
    check(
        "programma: eseguita all'orario e mostrata come eseguita",
        eseguite and "eseguita" in t,
        (mocks.CALLS[n0:], t),
    )
    t = testo(
        await call("hass_programma", dominio="light", servizio="turn_on", entity_id="light.cucina", quando="ieri 8:00")
    )
    check("programma: orario passato rifiutato", "già passato" in t, t)
    t = testo(
        await call(
            "hass_programma",
            dominio="shell_command",
            servizio="rm_rf",
            quando="tra 10 minuti",
        )
    )
    check("programma: stesse regole di sicurezza (dominio non consentito)", "non è abilitato" in t, t)
    n0 = len(mocks.CALLS)
    t = testo(
        await call(
            "hass_programma",
            dominio="lock",
            servizio="unlock",
            entity_id="lock.porta_ingresso",
            quando="domani 7:00",
            id_conversazione="casa",
        )
    )
    c = codice(t)
    check("programma: serratura chiede conferma", c and "sblocco Serratura Ingresso" in t, t)
    t = testo(await call("hass_programma", codice_conferma=c, id_conversazione="casa"))
    id_prog = t.split("[")[1].split("]")[0] if "[" in t else ""
    voce = next((v for v in t_prog.PROGRAMMATE.voci() if v["id"] == id_prog), {})
    check(
        "programma: dopo il sì programmata (non eseguita subito)",
        "Programmata" in t and voce.get("confermata") and len(mocks.CALLS) == n0,
        (t, voce),
    )
    t = testo(await call("hass_programma", azione="annulla", id=id_prog))
    check("programma: annulla", "Annullata" in t, t)
    # un'azione su serratura salvata senza conferma (es. file modificato a mano) non viene eseguita
    try:
        await t_prog.esegui_programmata(
            {"id": "x", "dominio": "lock", "servizio": "unlock", "entity_id": "lock.porta_ingresso", "dati": {}}
        )
        esito = "eseguita"
    except Exception as e:
        esito = str(e)
    check("programma: all'esecuzione la conferma è ricontrollata", "non confermata" in esito, esito)
    check(
        "programma: quando_da_testo",
        t_prog.quando_da_testo("tra 30 minuti") > datetime.now().astimezone() + timedelta(minutes=29),
    )
