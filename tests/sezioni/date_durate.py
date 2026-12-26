"""Test end-to-end: area date_durate."""

from comune import (
    check,
    sezione,
)

import nucleo.configurazione as n_cfg
import nucleo.utilita as n_util


async def esegui(k):
    # --- Parsing date/durate (unit test) ---
    sezione("date_durate")
    from datetime import datetime as D

    rif = D(2026, 11, 17, 15, 0, tzinfo=n_cfg.TZ)  # martedi
    casi = {
        "domani 9:00": (D(2026, 11, 18, 9, 0), True),
        "18/11/2026 15:30": (D(2026, 11, 18, 15, 30), True),
        "venerdì alle 20.30": (D(2026, 11, 20, 20, 30), True),
        "2026-12-24": (D(2026, 12, 24), False),
        "dopodomani": (D(2026, 11, 19), False),
        "16:45": (D(2026, 11, 17, 16, 45), True),
        "2026-11-20T10:00:00+00:00": (D(2026, 11, 20, 11, 0), True),
        "prossimo martedì 10": (D(2026, 11, 24, 10, 0), True),
    }
    for k, (atteso, ha) in casi.items():
        dt, h = n_util.parse_data_ora(k, riferimento=rif)
        check(f"parse_data_ora '{k}'", dt.replace(tzinfo=None) == atteso and h == ha, (dt, h))
    sera = D(2026, 12, 26, 18, 30, tzinfo=n_cfg.TZ)  # sabato sera
    casi = {
        "stasera alle 8": D(2026, 12, 26, 20, 0),
        "alle 8 di sera": D(2026, 12, 26, 20, 0),
        "stanotte alle 2": D(2026, 12, 27, 2, 0),
        "stanotte alle 11": D(2026, 12, 26, 23, 0),
        "domani mattina alle 7": D(2026, 12, 27, 7, 0),
        "domani pomeriggio alle 3": D(2026, 12, 27, 15, 0),
        "domani sera alle 8 e mezza": D(2026, 12, 27, 20, 30),
        "sabato alle 9": D(2027, 1, 2, 9, 0),
        "sabato alle 21": D(2026, 12, 26, 21, 0),
        "sabato prossimo alle 9": D(2027, 1, 2, 9, 0),
        "martedì della settimana prossima alle 10": D(2026, 12, 29, 10, 0),
        "18 novembre": D(2027, 11, 18),
        "il 3 gennaio alle 15": D(2027, 1, 3, 15, 0),
        "alle 15 del 28 dicembre": D(2026, 12, 28, 15, 0),
        "lunedì 28 dicembre alle 9": D(2026, 12, 28, 9, 0),
        "primo maggio": D(2027, 5, 1),
        "29/02": D(2028, 2, 29),
        "mezzogiorno": D(2026, 12, 27, 12, 0),
        "domani a mezzanotte": D(2026, 12, 28, 0, 0),
        "alle otto meno un quarto": D(2026, 12, 27, 7, 45),
        "7:30": D(2026, 12, 27, 7, 30),
        "tra 2 ore": D(2026, 12, 26, 20, 30),
        "tra 3 giorni alle 10": D(2026, 12, 29, 10, 0),
        "dopo domani": D(2026, 12, 28),
    }
    esiti = {t: n_util.parse_data_ora(t, riferimento=sera, futuro=True)[0].replace(tzinfo=None) for t in casi}
    check("date a voce, per eventi e timer", esiti == casi, {t: v for t, v in esiti.items() if v != casi[t]})
    passate = {
        "8:00": D(2026, 12, 26, 8, 0),
        "24/12": D(2026, 12, 24),
        "24 dicembre": D(2026, 12, 24),
        "lunedì": D(2026, 12, 21),
        "sabato alle 9": D(2026, 12, 26, 9, 0),
    }
    esiti = {t: n_util.parse_data_ora(t, riferimento=sera, passato=True)[0].replace(tzinfo=None) for t in passate}
    check("date a voce, per lo storico", esiti == passate, esiti)

    def errore(f, t):
        try:
            return f"accettato: {f(t)}"
        except n_util.UserError as e:
            return str(e)

    esiti = {
        t: errore(n_util.parse_data_ora, t) for t in ("martello", "marrone 5", "alle 25", "32/13", "domani mattina")
    }
    check("date non valide rifiutate", not any(e.startswith("accettato") for e in esiti.values()), esiti)
    # il 28 marzo 2027 alle 2 scatta l'ora legale
    legale = n_util.parse_data_ora("tra 2 ore", riferimento=D(2027, 3, 28, 1, 0, tzinfo=n_cfg.TZ))[0]
    check("'tra 2 ore' a cavallo dell'ora legale", (legale.hour, legale.minute) == (4, 0), legale)
    check(
        "solo_ora", n_util.solo_ora("alle 17") and not n_util.solo_ora("domani 17:00") and not n_util.solo_ora("oggi")
    )
    esiti = {t: errore(n_util.parse_durata, t) for t in ("mezzo", "2 ore e boh", "")}
    check("durate non valide rifiutate", not any(e.startswith("accettato") for e in esiti.values()), esiti)
    for k, v in {
        "un'ora e mezza": 5400,
        "due ore e mezza": 9000,
        "tre minuti": 180,
        "un minuto e mezzo": 90,
        "tre quarti d'ora": 2700,
        "quarantacinque minuti": 2700,
        "2 ore e 15": 8100,
        "1h30": 5400,
        "10m": 600,
        "1h30m": 5400,
        "1 ora e 15 minuti": 4500,
        "90s": 90,
        "25": 1500,
        "mezz'ora": 1800,
        "00:05:00": 300,
        "2 ore": 7200,
        "1,5 ore": 5400,
    }.items():
        check(f"parse_durata '{k}'", n_util.parse_durata(k) == v, n_util.parse_durata(k))
