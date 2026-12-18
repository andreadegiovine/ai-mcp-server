"""Test end-to-end: area home_assistant."""

import re
from datetime import datetime, timedelta

from comune import (
    DATA,
    check,
    mocks,
    sezione,
    testo,
)

import nucleo.configurazione as n_cfg


async def esegui(k):
    call = k.call
    # --- Home Assistant ---
    sezione("home_assistant")
    t = testo(await call("hass_cerca_entita", testo="temperatura soggiorno"))
    check(
        "hass cerca: temperatura soggiorno",
        t.split("\n")[1].startswith("- sensor.temperatura_soggiorno") and "[area: Soggiorno]" in t,
        t,
    )
    t = testo(await call("hass_cerca_entita", testo="autonomia mokka"))
    check("hass cerca: mokka", "sensor.mokka_autonomia" in t.split("\n")[1], t)
    t = testo(await call("hass_cerca_entita", testo="consumo energetico istantaneo"))
    check("hass cerca: consumo", "sensor.consumo_istantaneo" in t.split("\n")[1], t)
    t = testo(await call("hass_cerca_entita", dominio="light", area="cucina"))
    check("hass cerca per dominio+area", "light.cucina" in t and "light.soggiorno" not in t, t)
    t = testo(await call("hass_cerca_entita", testo="luci"))
    check("hass sinonimi italiani", "light.cucina" in t and "light.soggiorno" in t, t)
    t = testo(await call("hass_stato", entity_id="camera.giardino,light.soggiorno"))
    check("hass stato: segreti nascosti + brightness %", "SEGRETISSIMO" not in t and "50%" in t, t)
    t = testo(await call("hass_stato", entity_id="../../api/config"))
    check("hass stato: entity_id non valido", "non valido" in t, t)
    t = testo(await call("hass_stato", entity_id="light.inesistente"))
    check("hass stato: inesistente", "inesistente" in t, t)
    t = testo(await call("hass_cerca_entita"))
    check("hass panoramica", "Luci accese" in t and "Aree:" in t and "Sicurezza" in t, t)
    t = testo(await call("hass_storico", entity_id="sensor.temperatura_soggiorno", ore=6))
    check("hass storico numerico", "Min: 20" in t and "Max: 24.5" in t, t)
    q = mocks.HISTORY_RICHIESTE[-1]
    check(
        "hass storico: unità di misura presente (niente no_attributes) e fine del periodo inviata",
        "Min: 20 °C" in t and "no_attributes" not in q and "end_time" in q,
        (t, q),
    )
    oggi = datetime.now(n_cfg.TZ).date()
    tre_giorni_fa = (oggi - timedelta(days=3)).isoformat()
    t = testo(await call("hass_storico", entity_id="sensor.temperatura_soggiorno", inizio=tre_giorni_fa))
    ws = mocks.STATS_RICHIESTE[-1] if mocks.STATS_RICHIESTE else {}
    check(
        "hass storico: giorno passato senza dettaglio -> statistiche orarie",
        "Nessun dato nello storico dettagliato" in t
        and "un valore per ora" in t
        and "Media:" in t
        and "°C" in t
        and ws.get("period") == "hour",
        (t, ws),
    )
    fine_mese = oggi.replace(day=1) - timedelta(days=1)
    inizio_mese = fine_mese.replace(day=1)
    n_hist = len(mocks.HISTORY_RICHIESTE)
    t = testo(
        await call(
            "hass_storico",
            entity_id="sensor.energia_casa",
            inizio=inizio_mese.isoformat(),
            fine=fine_mese.isoformat(),
        )
    )
    ws = mocks.STATS_RICHIESTE[-1]
    atteso = sum(
        r["change"]
        for r in mocks._statistiche(
            "sensor.energia_casa",
            datetime.fromisoformat(ws["start_time"]),
            datetime.fromisoformat(ws["end_time"]),
            "day",
        )
    )
    check(
        "hass storico: consumo del mese scorso dalle statistiche giornaliere (totale in kWh)",
        ws["period"] == "day"
        and ws["statistic_ids"] == ["sensor.energia_casa"]
        and f"Totale nel periodo: {round(atteso, 2):g} kWh" in t
        and "Per giorno:" in t,
        (t, ws),
    )
    check(
        "hass storico: periodo lungo senza passare dallo storico dettagliato",
        len(mocks.HISTORY_RICHIESTE) == n_hist,
        mocks.HISTORY_RICHIESTE[n_hist:],
    )
    t = testo(
        await call(
            "hass_storico",
            entity_id="sensor.temperatura_soggiorno",
            inizio=(oggi - timedelta(days=365)).isoformat(),
            fine="oggi",
        )
    )
    check(
        "hass storico: un anno -> statistiche mensili",
        mocks.STATS_RICHIESTE[-1]["period"] == "month" and "un valore per mese" in t and "Per mese (media):" in t,
        t,
    )
    t = testo(await call("hass_storico", entity_id="sensor.temperatura_soggiorno", ore=24 * 30))
    check("hass storico: ore oltre i 7 giorni accettate", "ultime 720 ore" in t and "Statistiche" in t, t)
    t = testo(await call("hass_storico", entity_id="light.cucina", inizio=inizio_mese.isoformat()))
    check("hass storico: niente dati né statistiche -> spiegazione", "state_class" in t, t)
    t = testo(await call("hass_storico", entity_id="sensor.energia_casa", fine="oggi"))
    check("hass storico: fine senza inizio rifiutata", "indica anche 'inizio'" in t, t)
    t = testo(await call("hass_storico", entity_id="sensor.energia_casa", inizio="domani"))
    check("hass storico: periodo nel futuro rifiutato", "futuro" in t, t)
    t = testo(await call("hass_storico", entity_id="sensor.energia_casa", inizio="ieri", fine="ieri"))
    check("hass storico: 'ieri' = tutto il giorno", "un valore per ora" in t and "Totale nel periodo" in t, t)
    t = testo(await call("hass_servizi", dominio="homeassistant"))
    check("hass servizi filtra restart/reload", "restart" not in t and "reload" not in t and "turn_on" in t, t)
    t = testo(
        await call(
            "hass_esegui_servizio",
            dominio="light",
            servizio="turn_on",
            entity_id="light.cucina",
            dati={"brightness_pct": 40},
        )
    )
    check("hass accendi luce", "Eseguito light.turn_on" in t and "light.cucina" in t and "= on" in t, t)
    t = testo(
        await call(
            "hass_esegui_servizio",
            dominio="light",
            servizio="turn_off",
            entity_id="",
            dati='{"entity_id": "light.cucina"}',
        )
    )
    check("hass dati come stringa JSON", "Eseguito light.turn_off" in t, t)
    t = testo(await call("hass_esegui_servizio", dominio="homeassistant", servizio="restart"))
    check("hass blocca restart", "non è consentito" in t, t)
    t = testo(await call("hass_esegui_servizio", dominio="shell_command", servizio="rm_rf"))
    check("hass blocca domini non ammessi", "non è abilitato" in t, t)
    t = testo(await call("hass_esegui_servizio", dominio="camera", servizio="snapshot", entity_id="camera.giardino"))
    check("hass blocca camera", "non è abilitato" in t, t)
    t = testo(await call("hass_esegui_servizio", dominio="light", servizio="turn_on", entity_id="all"))
    check("hass blocca 'all'", "non consentito" in t, t)
    t = testo(await call("hass_esegui_servizio", dominio="light", servizio="turn_on", entity_id="switch.caldaia"))
    check("hass dominio/entità incoerenti", "non appartiene" in t, t)
    t = testo(await call("hass_esegui_servizio", dominio="light", servizio="turn_on", dati={"area_id": "cucina"}))
    check("hass blocca area_id", "area_id" in t, t)
    n0 = len(mocks.CALLS)
    t = testo(
        await call(
            "hass_esegui_servizio",
            dominio="lock",
            servizio="unlock",
            entity_id="lock.porta_ingresso",
            id_conversazione="casa",
        )
    )
    m_hass = re.search(r"codice_conferma='([A-F0-9]+)'", t)
    check(
        "hass serratura richiede conferma con codice (niente eseguito)",
        m_hass and "Confermi: sblocco Serratura Ingresso?" in t and len(mocks.CALLS) == n0,
        t,
    )
    t = testo(await call("hass_esegui_servizio", dominio="cover", servizio="open_cover", entity_id="cover.garage"))
    check("hass garage richiede conferma", "codice_conferma=" in t and "apro Basculante Garage" in t, t)
    t = testo(await call("hass_esegui_servizio", dominio="switch", servizio="turn_off", entity_id="switch.caldaia"))
    check("hass HASS_CONFIRM_ENTITIES", "codice_conferma=" in t, t)
    t = testo(
        await call(
            "hass_esegui_servizio",
            dominio="lock",
            servizio="unlock",
            entity_id="lock.porta_ingresso",
            conferma=True,
            id_conversazione="casa",
        )
    )
    check("hass: conferma=true non basta più", "codice_conferma=" in t and len(mocks.CALLS) == n0, t)
    t = testo(
        await call(
            "hass_esegui_servizio",
            codice_conferma=m_hass.group(1) if m_hass else "x",
            id_conversazione="altra",
        )
    )
    check("hass: codice di un'altra conversazione rifiutato", "altra conversazione" in t, t)
    t = testo(
        await call(
            "hass_esegui_servizio",
            codice_conferma=m_hass.group(1) if m_hass else "x",
            id_conversazione="casa",
        )
    )
    check("hass serratura con conferma", "Eseguito lock.unlock" in t and "unlocked" in t, t)
    t = testo(
        await call(
            "hass_esegui_servizio",
            dominio="weather",
            servizio="get_forecasts",
            entity_id="weather.casa",
            dati={"type": "daily"},
        )
    )
    check("hass servizio con risposta (return_response)", "forecast" in t, t)
    check("hass audit log", (DATA / "hass_audit.log").read_text().count("CALL") >= 4)
