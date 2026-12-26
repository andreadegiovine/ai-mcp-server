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

    # --- regole di sicurezza anche per scene e script (l'entità non è in entity_id) ---
    patch_ovunque("HASS_BLOCKED_ENTITIES", ["camera.*", "script.apri_*"])
    n0 = len(mocks.CALLS)
    try:
        t = testo(
            await call(
                "hass_esegui_servizio",
                dominio="scene",
                servizio="apply",
                dati={"entities": {"lock.porta_ingresso": "unlocked", "light.cucina": "on"}},
                id_conversazione="casa",
            )
        )
        check(
            "scene.apply su una serratura chiede conferma",
            codice(t) and "Serratura Ingresso" in t and len(mocks.CALLS) == n0,
            t,
        )
        t = testo(await call("hass_esegui_servizio", codice_conferma=codice(t), id_conversazione="casa"))
        check("scene.apply: eseguito dopo il sì", mocks.CALLS[-1][:2] == ("scene", "apply"), (t, mocks.CALLS[-1]))
        n0 = len(mocks.CALLS)
        t = testo(
            await call(
                "hass_esegui_servizio",
                dominio="scene",
                servizio="create",
                dati={"scene_id": "x", "snapshot_entities": ["camera.giardino"]},
            )
        )
        check("scene.create con un'entità vietata rifiutata", len(mocks.CALLS) == n0 and "camera" in t, t)
        t = testo(
            await call(
                "hass_esegui_servizio", dominio="scene", servizio="apply", dati={"entities": {"light.cucina": "on"}}
            )
        )
        check("scene.apply su una luce: subito", "Eseguito scene.apply" in t, t)
        n0 = len(mocks.CALLS)
        t = testo(await call("hass_esegui_servizio", dominio="script", servizio="apri_cancello"))
        t2 = testo(await call("hass_programma", dominio="script", servizio="apri_cancello", quando="tra 1 ora"))
        check("script bloccato: non parte nemmeno con il suo nome", "bloccata" in t and "bloccata" in t2, (t, t2))
        check("script bloccato: nessuna chiamata", len(mocks.CALLS) == n0, mocks.CALLS[n0:])
        t = testo(await call("hass_esegui_servizio", dominio="script", servizio="buonanotte"))
        check("script normale con il suo nome: eseguito", "Eseguito script.buonanotte" in t, t)
    finally:
        patch_ovunque("HASS_BLOCKED_ENTITIES", ["camera.*"])

    # --- il codice dell'allarme non compare in domande, risposte e registri ---
    PIN = "740199"
    t = testo(
        await call(
            "hass_esegui_servizio",
            dominio="lock",
            servizio="unlock",
            entity_id="lock.porta_ingresso",
            dati={"code": PIN},
            id_conversazione="casa",
        )
    )
    await call("hass_esegui_servizio", codice_conferma=codice(t), id_conversazione="casa")
    audit = (DATA / "hass_audit.log").read_text()
    check(
        "codice dell'allarme: usato ma nascosto in anteprima e registro",
        PIN not in t and PIN not in audit and "•••" in audit and mocks.CALLS[-1][2].get("code") == PIN,
        (t, mocks.CALLS[-1]),
    )

    # --- azioni programmate con Home Assistant spento ---
    import tools.home_assistant as t_ha

    attese, t_prog.ATTESE_TENTATIVI = t_prog.ATTESE_TENTATIVI, (0.2, 0.2)
    vero = t_ha.HASS._req
    tentativi = []

    def spento(quante):
        def req(metodo, path, **kw):
            if "light" in path or path == "/api/states":
                tentativi.append(path)
                if len(tentativi) <= quante:
                    raise t_ha.HassNonRaggiungibile("Home Assistant non raggiungibile.")
            return vero(metodo, path, **kw)

        return req

    def aggiungi(ritardo=0.1, **campi):
        return t_prog.PROGRAMMATE.aggiungi(
            {
                "dominio": "light",
                "servizio": "turn_on",
                "entity_id": "light.cucina",
                "dati": {},
                "quando": (datetime.now(t_prog.TZ) + timedelta(seconds=ritardo)).isoformat(),
                "confermata": False,
                **campi,
            }
        )

    async def conclusa(v):
        for _ in range(60):
            await asyncio.sleep(0.1)
            attuale = next(x for x in t_prog.PROGRAMMATE.voci() if x["id"] == v["id"])
            if attuale["stato"] != "programmata" and v["id"] not in t_prog.PROGRAMMATE._attese:
                return attuale
        return attuale

    try:
        t_ha.HASS._stati_ts = 0
        t_ha.HASS._req = spento(1)
        v = await conclusa(aggiungi())
        check(
            "programma: riprova se Home Assistant torna",
            v["stato"] == "eseguita" and len(tentativi) >= 2,
            (v, tentativi),
        )
        tentativi.clear()
        t_ha.HASS._stati_ts = 0
        t_ha.HASS._req = spento(99)
        n0, detti = len(mocks.CALLS), len(mocks.BRIDGE["announces"])
        v = await conclusa(aggiungi())
        avvisi = [c for c in mocks.CALLS[n0:] if c[0] == "notify"]
        check(
            "programma: dopo i tentativi avvisa sul telefono",
            v["stato"] == "errore" and len(tentativi) == 3 and avvisi and "non eseguita" in avvisi[0][2]["message"],
            (v, tentativi, avvisi),
        )
        t_ha.HASS._req = vero
        t_prog.FUNZIONALITA["notifica_telefono"] = False
        v = await conclusa(
            aggiungi(-600, dominio="lock", servizio="unlock", entity_id="lock.porta_ingresso", confermata=True)
        )
        frase = mocks.BRIDGE["announces"][detti:]
        check(
            "programma: serratura non aperta con 10 minuti di ritardo, avviso a voce",
            v["stato"] == "saltata" and frase and "sblocco lock.porta_ingresso" in frase[-1]["text"],
            (v, frase),
        )
        del mocks.BRIDGE["announces"][detti:]  # non è un annuncio dei timer, controllati più avanti
        v = await conclusa(aggiungi(-600))
        check("programma: luce accesa anche con 10 minuti di ritardo", v["stato"] == "eseguita", v)
    finally:
        t_prog.FUNZIONALITA["notifica_telefono"] = True
        t_prog.ATTESE_TENTATIVI, t_ha.HASS._req = attese, vero

    # --- storico: consumi dei contatori e media pesata nel tempo ---
    inizio = datetime(2026, 12, 26, tzinfo=t_prog.TZ)

    def punti(coppie, **attr):
        p = [{"last_changed": (inizio + timedelta(minutes=m)).isoformat(), "state": s} for m, s in coppie]
        p[0]["attributes"] = attr
        return p

    fine = inizio + timedelta(hours=12, minutes=10)
    contatore = punti(
        [(0, "100"), (60, "103"), (120, "unavailable"), (180, "0.5"), (240, "2")], state_class="total_increasing"
    )
    t = t_ha._formatta_dettaglio("sensor.energia", "oggi", contatore, "kWh", inizio, fine)
    check("storico: consumo di un contatore, anche se si azzera", "Consumo nel periodo" in t and ": 5 kWh" in t, t)
    temperatura = punti(
        [(0, "20"), (360, "20"), (700, "20"), (720, "24"), (725, "unavailable")], state_class="measurement"
    )
    t = t_ha._formatta_dettaglio("sensor.t", "oggi", temperatura, "°C", inizio, fine)
    check("storico: media pesata sulla durata", "Media: 20.03 °C" in t, t)
