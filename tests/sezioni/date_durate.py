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
    for k, v in {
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
