"""Test end-to-end: area avanzamento (notifiche di avanzamento MCP) e istantanea degli strumenti."""

import asyncio
import json
import os
import re
import time
from pathlib import Path

from comune import W, check, sezione, testo
from mcp.server.fastmcp import Context

import nucleo.avanzamento as n_av

ISTANTANEA = Path(__file__).resolve().parent.parent / "dati" / "strumenti.json"


def _descrizione_strumenti(tools: dict) -> dict:
    """Quello che il client mette nel prompt del modello: deve restare identico."""
    return {
        n: {
            "title": t.title,
            "description": t.description,
            "inputSchema": t.inputSchema,
            "annotations": t.annotations.model_dump(exclude_none=True) if t.annotations else None,
            "meta": t.meta,
        }
        for n, t in sorted(tools.items())
    }


async def esegui(k):
    sezione("avanzamento")
    attuale = _descrizione_strumenti(k.tools)
    if os.environ.get("AGGIORNA_ISTANTANEA") == "1":  # solo per un cambiamento voluto degli strumenti
        ISTANTANEA.write_text(json.dumps(attuale, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    salvata = json.loads(ISTANTANEA.read_text())
    diversi = sorted(n for n in set(attuale) | set(salvata) if attuale.get(n) != salvata.get(n))
    check("strumenti invariati: nomi, descrizioni, schemi, annotazioni e meta", not diversi, diversi)

    # --- notifiche di avanzamento (notifications/progress) con un vero client MCP ---
    async def chiama(nome: str, **argomenti):
        ricevute = []

        async def cb(progress, total, message):
            ricevute.append((time.monotonic(), progress, total, message))

        if nome in k.richiede_id:
            argomenti.setdefault("id_conversazione", "avanzamento")
        r = await k.s.call_tool(nome, argomenti, progress_callback=cb)
        await asyncio.sleep(0.1)  # le notifiche arrivano prima della risposta, ma lascia finire il callback
        return testo(r), ricevute

    t, ricevute = await chiama("scarica_file", url=W + "/lento.bin", percorso_destinazione="lento.bin")
    messaggi = [m for _, _, _, m in ricevute]
    valori = [p for _, p, _, _ in ricevute]
    intervalli = [b[0] - a[0] for a, b in zip(ricevute, ricevute[1:], strict=False)]
    check(
        "avanzamento: download con messaggio iniziale, byte ricevuti e totale",
        "Scaricato" in t
        and len(ricevute) >= 3
        and ricevute[0][1:] == (0, None, "Avvio del download…")
        and all(re.fullmatch(r"Scarico da 127\.0\.0\.1: \d,\d di 3,0 MB", m) for m in messaggi[1:])
        and all(tot == 12 * 256 * 1024 and p <= tot for _, p, tot, _ in ricevute[1:]),
        ricevute,
    )
    check(
        "avanzamento: progress sempre crescente, al massimo una notifica al secondo",
        all(b > a for a, b in zip(valori, valori[1:], strict=False)) and all(i >= 0.9 for i in intervalli[1:]),
        (valori, intervalli),
    )
    check(
        "avanzamento: messaggi brevi (max 80 caratteri) e senza percorso o parametri dell'URL",
        all(len(m) <= 80 and "lento.bin" not in m for m in messaggi),
        messaggi,
    )

    attesa = n_av.INTERVALLO_ATTESA
    n_av.INTERVALLO_ATTESA = 2  # nei test l'attesa senza passi nuovi è più breve
    try:
        t, ricevute = await chiama("terminale_esegui", comando="sleep 5; echo finito")
    finally:
        n_av.INTERVALLO_ATTESA = attesa
    messaggi = [m for _, _, _, m in ricevute]
    check(
        "avanzamento: comando lungo, poi il tempo trascorso senza l'output",
        "finito" in t
        and messaggi[:2] == ["Avvio del comando…", "Comando in esecuzione"]
        and any(re.fullmatch(r"Comando in esecuzione… \d+ s", m) for m in messaggi)
        and not any("finito" in m for m in messaggi),
        messaggi,
    )

    # regole dell'invio, con un contesto finto: frequenza, ultimo passo, attesa, messaggi puliti
    class CtxFinto:
        def __init__(self):
            self.inviate = []

        async def report_progress(self, progress, total=None, message=None):
            self.inviate.append((time.monotonic(), progress, total, message))

    finto = CtxFinto()
    a = n_av.Avanzamento(finto, "Avvio della prova…")
    token = n_av._CORRENTE.set(a)
    attesa = n_av.INTERVALLO_ATTESA
    n_av.INTERVALLO_ATTESA = 2
    try:
        await a.avvia()
        for i in range(1, 301):  # ciclo veloce: 300 passi in 1,5 secondi
            await asyncio.to_thread(n_av.avanza, f"Elaboro l'elemento {i} di 300", i, 300)
            await asyncio.sleep(0.005)
        await asyncio.sleep(1.3)  # l'ultimo passo arriva entro un secondo
        await asyncio.sleep(2.5)  # poi, senza passi nuovi, un messaggio con il tempo trascorso
        n_av.avanza("Chiave usata: ghp_abcdefghijklmnopqrstuvwxyz0123456789 " + "lungo " * 30)
        await asyncio.sleep(1.2)
    finally:
        await a.ferma()
        n_av._CORRENTE.reset(token)
        n_av.INTERVALLO_ATTESA = attesa
    n_av.avanza("dopo la fine")  # fuori dalla chiamata: nessun effetto
    inviate = finto.inviate
    valori = [p for _, p, _, _ in inviate]
    messaggi = [m for _, _, _, m in inviate]
    check(
        "avanzamento: ciclo veloce, al massimo una notifica al secondo e l'ultimo passo inviato",
        4 <= len(inviate) <= 10
        and all(b[0] - a[0] >= 0.95 for a, b in zip(inviate, inviate[1:], strict=False))
        and all(b > a for a, b in zip(valori, valori[1:], strict=False))
        and "Elaboro l'elemento 300 di 300" in messaggi,
        inviate,
    )
    check(
        "avanzamento: senza passi nuovi, il messaggio con il tempo trascorso (progress crescente)",
        any(re.fullmatch(r"Elaboro l'elemento 300 di 300… \d+ s", m) for m in messaggi),
        messaggi,
    )
    check(
        "avanzamento: messaggi senza segreti e tagliati a 80 caratteri",
        all(len(m) <= 80 for m in messaggi)
        and not any("abcdefghij" in m for m in messaggi)
        and any(m.startswith("Chiave usata:") and m.endswith("…") for m in messaggi)
        and "dopo la fine" not in messaggi,
        messaggi,
    )

    t, ricevute = await chiama("calcola", espressione="2+2")
    check("avanzamento: i tool veloci non inviano notifiche", t.endswith("= 4") and not ricevute, ricevute)
    t = testo(await k.call("terminale_esegui", comando="echo senza-token"))
    check("avanzamento: senza progressToken il tool funziona come prima", "senza-token" in t, t)

    originale = Context.report_progress

    async def guasto(self, *a, **kw):
        raise RuntimeError("stream chiuso")

    Context.report_progress = guasto
    try:
        t, _ = await chiama("terminale_esegui", comando="sleep 1.5; echo ancora-vivo")
    finally:
        Context.report_progress = originale
    check("avanzamento: un errore nell'invio non fa fallire il tool", "ancora-vivo" in t and "Errore" not in t, t)
