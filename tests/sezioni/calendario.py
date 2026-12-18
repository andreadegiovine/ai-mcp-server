"""Test end-to-end: area calendario."""

import re

from comune import (
    check,
    sezione,
)

import tools.calendario_google as t_cal


async def esegui(k):
    # --- Calendar (servizio Google simulato) ---
    sezione("calendario")

    class Req:
        def __init__(self, v):
            self.v = v

        def execute(self):
            return self.v

    class Events:
        def __init__(self):
            self.db = {}

        def list(self, **p):
            return Req(
                {"items": [e for e in self.db.values() if not p.get("q") or p["q"].lower() in e["summary"].lower()]}
            )

        def insert(self, calendarId, body):
            e = dict(body, id=f"ev{len(self.db)}", htmlLink="https://calendar.google.com/x")
            self.db[e["id"]] = e
            return Req(e)

        def get(self, calendarId, eventId):
            return Req(self.db[eventId])

        def patch(self, calendarId, eventId, body):
            self.db[eventId].update(body)
            return Req(self.db[eventId])

        def delete(self, calendarId, eventId):
            self.db.pop(eventId)
            return Req("")

    class Svc:
        ev = Events()

        def events(self):
            return self.ev

        def calendarList(self):
            return type(
                "C",
                (),
                {
                    "list": lambda s: Req(
                        {"items": [{"id": "primary", "summary": "Io", "primary": True, "accessRole": "owner"}]}
                    )
                },
            )()

    t_cal.CALENDARIO._svc = Svc()
    t = await t_cal.calendario_salva_evento(
        titolo="Dentista", inizio="domani 15:00", durata_minuti=45, luogo="Siracusa", promemoria_minuti=30
    )
    check("calendario crea", "Dentista" in t and "15:00–15:45" in t and "Siracusa" in t, t)
    body = Svc.ev.db["ev0"]
    check(
        "calendario promemoria + timezone",
        body["reminders"]["overrides"][0]["minutes"] == 30 and body["start"]["timeZone"] == "Europe/Rome",
        body,
    )
    t = await t_cal.calendario_salva_evento(titolo="Ferie", inizio="2026-12-24", fine="2026-12-26")
    check("calendario evento giornata intera", "tutto il giorno, 3 giorni" in t, t)
    t = await t_cal.calendario_eventi(giorni=60, cerca="dent")
    check("calendario eventi + filtro", "Dentista" in t and "Ferie" not in t, t)
    t = await t_cal.calendario_salva_evento(event_id="ev0", inizio="domani 17:00")
    check("calendario modifica mantiene durata", "17:00–17:45" in t, t)
    t = await t_cal.calendario_elimina_evento(event_id="ev0", id_conversazione="agenda")
    m_cal = re.search(r"codice_conferma='([A-F0-9]+)'", t)
    check(
        "calendario elimina chiede conferma con codice",
        m_cal and "Elimino l'evento «Dentista»" in t and "ev0" in Svc.ev.db,
        t,
    )
    t = await t_cal.calendario_elimina_evento(codice_conferma=m_cal.group(1) if m_cal else "x")
    check("calendario elimina: codice senza la conversazione giusta rifiutato", "altra conversazione" in t, t)
    t = await t_cal.calendario_elimina_evento(
        codice_conferma=m_cal.group(1) if m_cal else "x", id_conversazione="agenda"
    )
    check("calendario elimina", "eliminato" in t and "ev0" not in Svc.ev.db, t)
    t = await t_cal.calendario_eventi(elenca_calendari=True)
    check("calendario lista", "primary" in t, t)
