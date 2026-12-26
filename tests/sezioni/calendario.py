"""Test end-to-end: area calendario."""

import re
from datetime import timedelta

from comune import (
    check,
    sezione,
)

import tools.calendario_google as t_cal
from nucleo.utilita import now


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
    await _modifiche(Svc.ev.db)
    await _ricorrenti(Svc.ev.db)
    t = await t_cal.calendario_eventi(elenca_calendari=True)
    check("calendario lista", "primary" in t, t)


async def _errore(coro):
    try:
        return await coro
    except Exception as e:
        return str(e)


async def _modifiche(db):
    """La parte non indicata (giorno, ora, durata) resta quella dell'evento."""
    salva = t_cal.calendario_salva_evento
    tra5 = now().date() + timedelta(days=5)
    domani = now().date() + timedelta(days=1)

    def tempi():
        return db["ev"]["start"], db["ev"]["end"]

    def azzera(inizio, fine, campo="dateTime"):
        db["ev"] = {"id": "ev", "summary": "Riunione", "start": {campo: inizio}, "end": {campo: fine}}

    azzera(f"{tra5}T10:00:00+01:00", f"{tra5}T11:30:00+01:00")
    await salva(event_id="ev", inizio="alle 17")
    i, f = tempi()
    check(
        "calendario: 'alle 17' cambia l'ora e non il giorno",
        i["dateTime"].startswith(f"{tra5}T17:00") and f["dateTime"].startswith(f"{tra5}T18:30"),
        (i, f),
    )
    await salva(event_id="ev", inizio="domani")
    i, f = tempi()
    check(
        "calendario: 'domani' cambia il giorno e non l'ora",
        i["dateTime"].startswith(f"{domani}T17:00") and f["dateTime"].startswith(f"{domani}T18:30"),
        (i, f),
    )
    await salva(event_id="ev", fine="19:15")
    i, f = tempi()
    check(
        "calendario: solo l'ora di fine", f["dateTime"].startswith(f"{domani}T19:15") and "T17:00" in i["dateTime"], f
    )
    await salva(event_id="ev", tutto_il_giorno=True)
    i, f = tempi()
    check("calendario: da orario a tutto il giorno", i["date"] == str(domani) and i["dateTime"] is None, (i, f))

    azzera(str(tra5), str(tra5 + timedelta(days=1)), "date")
    t = await salva(event_id="ev", inizio="alle 15")
    i, f = tempi()
    check(
        "calendario: un orario su un evento di tutto il giorno",
        i["dateTime"].startswith(f"{tra5}T15:00") and i["date"] is None and "15:00–16:00" in t,
        (t, i, f),
    )
    azzera(str(tra5), str(tra5 + timedelta(days=3)), "date")
    await salva(event_id="ev", inizio="domani")
    i, f = tempi()
    check(
        "calendario: evento di più giorni spostato intero",
        i == {"date": str(domani)} and f == {"date": str(domani + timedelta(days=3))},
        (i, f),
    )
    t = await _errore(salva(event_id="ev", fine="alle 18"))
    check("calendario: solo l'ora di fine su un evento di tutto il giorno", "anche l'ora di inizio" in t, t)

    t = await salva(titolo="Cena", inizio="domani 22:00", fine="1:00")
    check("calendario: fine dopo mezzanotte", "22:00–" in t and "01:00" in t, t)
    t = await salva(titolo="Corso", inizio="domani 15:00", fine="domani alle 16:30")
    check("calendario: fine con lo stesso giorno a parole", "15:00–16:30" in t, t)
    t = await salva(titolo="Corso", inizio="domani 15:00", fine="alle 4")
    check("calendario: 'dalle 15 alle 4' sono le 16", "15:00–16:00" in t, t)


async def _ricorrenti(db):
    salva = t_cal.calendario_salva_evento
    t = await salva(titolo="Palestra", inizio="domani 18:00", ripeti="ogni lunedì e giovedì fino al 30/6/2027")
    ev = db[max(db, key=lambda k: list(db).index(k))]
    giorno = t_cal._evento_dt(ev["start"])[0]
    check(
        "calendario: evento ricorrente, dal primo giorno previsto",
        ev["recurrence"][0].startswith("RRULE:FREQ=WEEKLY;BYDAY=MO,TH;UNTIL=2027")
        and giorno.weekday() in (0, 3)
        and "lunedì, giovedì" in t
        and "fino al 30/06/2027" in t,
        (t, ev),
    )
    t = await t_cal.calendario_elimina_evento(event_id=ev["id"], id_conversazione="agenda")
    check("calendario: elimina la serie, detto nella domanda", "tutte le sue ripetizioni" in t, t)
    db["ev_1"] = {**ev, "id": "ev_1", "recurringEventId": ev["id"]}
    db["ev_1"].pop("recurrence")
    t = await t_cal.calendario_elimina_evento(event_id="ev_1", id_conversazione="agenda")
    check("calendario: elimina una sola data, detto nella domanda", "solo per il" in t and "restano" in t, t)
    t = await t_cal.calendario_eventi(giorni=30, cerca="palestra")
    check("calendario: l'elenco dà l'id della serie", f"id di tutta la serie: {ev['id']}" in t, t)
    t = await _errore(salva(event_id="ev_1", ripeti="ogni giorno"))
    check("calendario: ripetizione di una sola data rifiutata, con l'id giusto", ev["id"] in t, t)
    await salva(event_id=ev["id"], ripeti="no")
    check("calendario: ripetizione tolta", db[ev["id"]]["recurrence"] == [], db[ev["id"]])
    t = await salva(titolo="Compleanno", inizio="24/05/2027", ripeti="ogni anno")
    check("calendario: compleanno ogni anno", "ogni anno" in t and "tutto il giorno" in t, t)
    t = await _errore(salva(titolo="X", inizio="domani", ripeti="quando capita"))
    check("calendario: ripetizione non capita, con esempi", "ogni lunedì" in t, t)
