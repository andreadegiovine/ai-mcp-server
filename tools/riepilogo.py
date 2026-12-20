"""Strumento: riepilogo della giornata (meteo, agenda, timer e sveglie, situazione della casa) in una chiamata."""

import asyncio

from mcp.server.fastmcp import Context

from nucleo.avanzamento import avanza
from nucleo.server import FUNZIONALITA, tool
from nucleo.utilita import GIORNI, MESI, now


async def _meteo() -> str | None:
    from tools import meteo

    if not meteo.METEO_DEFAULT_LOCALITA:
        return None
    testo = await meteo.meteo(giorni=1)
    righe = testo.splitlines()
    scelte = [r for r in righe if r.startswith("ADESSO")] + [r[2:] for r in righe if r.startswith("- ")][:1]
    return "\n".join(scelte) or testo[:400]


async def _agenda() -> str | None:
    if not FUNZIONALITA.get("calendar"):
        return None
    from tools.calendario_google import calendario_eventi

    testo = await calendario_eventi(da="oggi", a="oggi")
    righe = [r for r in testo.splitlines()[1:] if not r.lstrip().startswith("[id:")]
    return "\n".join(righe) if righe else "Nessun impegno oggi."


async def _timer() -> str | None:
    if not FUNZIONALITA.get("timer"):
        return None
    from tools.timer import _lista_timer

    testo = await _lista_timer()
    return None if testo.startswith("Timer/sveglie attivi: 0") and len(testo.splitlines()) == 1 else testo


async def _casa() -> str | None:
    if not FUNZIONALITA.get("hass"):
        return None
    from tools.home_assistant import client_hass

    stati = await asyncio.to_thread(client_hass().stati)

    def nomi(pred) -> list[str]:
        return [(e.get("attributes") or {}).get("friendly_name") or e["entity_id"] for e in stati if pred(e)]

    def dc(e):
        return (e.get("attributes") or {}).get("device_class")

    righe = []
    luci = nomi(lambda e: e["entity_id"].startswith("light.") and e["state"] == "on")
    if luci:
        righe.append(f"Luci accese ({len(luci)}): " + ", ".join(luci[:8]) + (" e altre" if len(luci) > 8 else ""))
    aperte = nomi(
        lambda e: (
            (
                e["entity_id"].startswith("binary_sensor.")
                and dc(e) in ("door", "window", "garage_door", "opening")
                and e["state"] == "on"
            )
            or (e["entity_id"].startswith("cover.") and dc(e) in ("garage", "gate", "door") and e["state"] == "open")
        )
    )
    if aperte:
        righe.append("Aperti: " + ", ".join(aperte))
    sbloccate = nomi(lambda e: e["entity_id"].startswith("lock.") and e["state"] == "unlocked")
    if sbloccate:
        righe.append("Serrature aperte: " + ", ".join(sbloccate))
    allarmi = nomi(lambda e: e["entity_id"].startswith("alarm_control_panel.") and e["state"] == "triggered")
    if allarmi:
        righe.append("ALLARME SCATTATO: " + ", ".join(allarmi))
    clima = [
        f"{(e.get('attributes') or {}).get('friendly_name', e['entity_id'])} "
        f"{(e.get('attributes') or {}).get('current_temperature', '?')}°C"
        for e in stati
        if e["entity_id"].startswith("climate.") and e["state"] not in ("off", "unavailable")
    ]
    if clima:
        righe.append("Riscaldamento/clima attivo: " + ", ".join(clima))
    return "\n".join(righe) or "Tutto tranquillo: nessuna luce accesa, niente aperto."


@tool(
    "riepilogo_giornata",
    title="Riepilogo della giornata",
    description=(
        "Riepilogo in una sola chiamata di data, meteo (località METEO_DEFAULT_LOCALITA), impegni di oggi, timer "
        "e sveglie attivi e situazione della casa (luci accese, porte o garage aperti, allarmi). Usalo per "
        "'buongiorno', 'com'è la giornata?', 'cosa c'è oggi?', 'com'è la situazione?'. Riassumilo a voce in "
        "poche frasi."
    ),
    read_only=True,
    annunci=[
        "Preparo il riepilogo…",
        "Vediamo com'è la giornata…",
        "Raccolgo le informazioni di oggi…",
        "Faccio il punto della giornata…",
    ],
    avanzamento="Preparo il riepilogo…",
)
async def riepilogo_giornata(ctx: Context | None = None) -> str:
    adesso = now()
    sezioni = [
        ("Meteo", _meteo()),
        ("Agenda di oggi", _agenda()),
        ("Timer e sveglie", _timer()),
        ("Casa", _casa()),
    ]
    pronte: list[str] = []

    async def segui(titolo: str, coro):
        """Le parti si raccolgono in parallelo: l'avanzamento conta quelle pronte."""
        try:
            return await coro
        finally:
            pronte.append(titolo.split()[0].lower())
            avanza(
                f"Raccolgo le informazioni: {len(pronte)} di {len(sezioni)} ({', '.join(pronte)})",
                len(pronte),
                len(sezioni),
            )

    avanza(f"Raccolgo le informazioni: 0 di {len(sezioni)}", 0, len(sezioni))
    risultati = await asyncio.gather(*(segui(t, c) for t, c in sezioni), return_exceptions=True)
    righe = [f"Oggi è {GIORNI[adesso.weekday()]} {adesso.day} {MESI[adesso.month - 1]}, ore {adesso:%H:%M}."]
    for (titolo, _), r in zip(sezioni, risultati, strict=True):
        if r is None:
            continue
        testo = f"non disponibile ({str(r)[:120]})" if isinstance(r, BaseException) else r
        righe.append(f"\n{titolo}:\n{testo}")
    return "\n".join(righe)
