"""Strumento: registro delle attività con effetti all'esterno (invii, comandi alla casa, azioni programmate)."""

import asyncio
import re
from datetime import datetime

from nucleo.configurazione import DATA_DIR
from nucleo.server import tool
from nucleo.utilita import fmt_dt, normalizza

# le righe scritte prima che i codici venissero nascosti possono contenere il PIN dell'allarme
_RE_CODICI = re.compile(r"""(["'](?:code|pin|password|passcode)["']\s*:\s*)("[^"]*"|'[^']*'|\d+)""", re.I)

_REGISTRI = {"invii.log": "invio", "hass_audit.log": "casa"}


def _righe() -> list[tuple[datetime, str, str]]:
    voci = []
    for nome, tipo in _REGISTRI.items():
        for file in sorted(DATA_DIR.glob(nome + "*")):  # anche le copie ruotate
            try:
                righe = file.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for riga in righe:
                data, _, testo = riga.partition(" ")
                try:
                    voci.append((datetime.fromisoformat(data), tipo, _RE_CODICI.sub(r'\1"•••"', testo.strip())))
                except ValueError:
                    continue
    return voci


@tool(
    "registro_attivita",
    title="Registro delle attività",
    description=(
        "Mostra le ultime azioni con effetti all'esterno: email, WhatsApp, notifiche e push inviati, eventi del "
        "calendario eliminati, comandi e azioni programmate di Home Assistant. Usalo per 'cosa hai fatto?', "
        "'hai mandato la mail?', 'chi ha aperto il garage?'. 'filtro' cerca per testo."
    ),
    read_only=True,
    annunci=[
        "Controllo il registro…",
        "Vedo cosa è stato fatto…",
        "Consulto lo storico delle azioni…",
        "Guardo le ultime attività…",
    ],
)
async def registro_attivita(numero: int = 20, filtro: str = "") -> str:
    voci = await asyncio.to_thread(_righe)
    parole = normalizza(filtro).split()
    if parole:
        voci = [v for v in voci if all(p in normalizza(v[2]) for p in parole)]
    voci.sort(key=lambda v: v[0], reverse=True)
    n = max(1, min(int(numero or 20), 200))
    if not voci:
        return "Nessuna attività registrata" + (f" per '{filtro}'." if filtro.strip() else ".")
    righe = [f"- {fmt_dt(d)} [{tipo}] {testo[:300]}" for d, tipo, testo in voci[:n]]
    return f"Ultime attività ({min(n, len(voci))} di {len(voci)}, le più recenti prima):\n" + "\n".join(righe)
