"""Test end-to-end: eventi del bridge Echo (POST /echo/events): accesso, musica, lavori annullati, allarmi."""

import json
import logging
import os
import subprocess
import time

import httpx
from comune import asyncio, check, mocks, sezione, t_musica, testo
from mcp import ClientSession, types
from mcp.client.streamable_http import streamablehttp_client
from starlette.applications import Starlette
from starlette.routing import Route

import nucleo.eventi_echo as n_eventi
import tools.terminale as t_term

BASE = "http://127.0.0.1:18000"
EVENTI = BASE + "/echo/events"
TOKEN = "token-di-prova-per-gli-eventi"
ECHO = mocks.ECHO_NOME


class Righe(logging.Handler):
    """Raccoglie le righe scritte nel log durante un controllo, al livello normale del server (con pytest è un altro)."""

    def __init__(self):
        super().__init__(logging.DEBUG)
        self.righe = []

    def emit(self, record):
        self.righe.append(f"{record.levelname} {record.getMessage()}")

    def __enter__(self):
        logging.getLogger().addHandler(self)
        self.livello = n_eventi.logger.level
        n_eventi.logger.setLevel(logging.INFO)
        return self

    def __exit__(self, *a):
        logging.getLogger().removeHandler(self)
        n_eventi.logger.setLevel(self.livello)

    def con(self, *parole):
        return [r for r in self.righe if all(p in r for p in parole)]


async def attendi(condizione, secondi=8.0):
    fine = time.monotonic() + secondi
    while not condizione() and time.monotonic() < fine:
        await asyncio.sleep(0.05)
    return condizione()


async def esegui(k):
    sezione("eventi_echo")
    async with httpx.AsyncClient(trust_env=False, timeout=5) as http:

        async def manda(**evento):
            r = await http.post(EVENTI, json=evento)
            await attendi(lambda: not n_eventi._in_corso)
            return r.status_code

        await _accesso(http)
        await _registro(http, manda)
        await _musica(k.call, manda)
        await _annullati(k.call, manda)
    await _primo_piano()


async def _accesso(http):
    corpo = {"echo": ECHO, "type": "event", "entity": "button", "event": "action"}
    codici = {
        "evento": (await http.post(EVENTI, json=corpo)).status_code,
        "resto del server": (await http.post(BASE + "/", json=corpo)).status_code,
        "percorso simile": (await http.post(EVENTI + "/altro", json=corpo)).status_code,
        "GET": (await http.get(EVENTI)).status_code,
    }
    check(
        "senza token: aperto dalla rete interna, il resto del server chiede ancora la chiave",
        codici == {"evento": 204, "resto del server": 401, "percorso simile": 401, "GET": 405},
        codici,
    )

    app = Starlette(routes=[Route("/echo/events", n_eventi.ricevi, methods=["POST"])])

    async def da(ip, **headers):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(ip, 1))) as c:
            return (await c.post("http://x/echo/events", json=corpo, headers=headers)).status_code

    esiti = {
        "bridge": await da("192.168.178.142"),
        "bridge IPv4 su IPv6": await da("::ffff:192.168.178.142"),
        "internet": await da("8.8.8.8"),
        "internet IPv4 su IPv6": await da("::ffff:8.8.8.8"),
        "nginx": await da("192.168.178.10", **{"X-Forwarded-For": "8.8.8.8"}),
        "pagina web": await da("192.168.178.20", Origin="https://sito.example"),
    }
    check(
        "senza token: rifiutati internet, i proxy e le pagine web",
        list(esiti.values()) == [204, 204, 403, 403, 403, 403],
        esiti,
    )

    n_eventi.ECHO_EVENTI_TOKEN = TOKEN
    try:
        with Righe() as log:
            esiti = {
                "giusto": (await http.post(f"{EVENTI}?token={TOKEN}", json=corpo)).status_code,
                "sbagliato": (await http.post(f"{EVENTI}?token={TOKEN}x", json=corpo)).status_code,
                "non ASCII": (await http.post(f"{EVENTI}?token=è", json=corpo)).status_code,
                "assente": (await http.post(EVENTI, json=corpo)).status_code,
                "chiave API al posto del token": (
                    await http.post(EVENTI, json=corpo, headers={"Authorization": "Bearer chiave-test"})
                ).status_code,
                "token su un altro percorso": (await http.post(f"{BASE}/?token={TOKEN}", json=corpo)).status_code,
                "giusto da internet": None,
            }
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("8.8.8.8", 1))) as c:
                r = await c.post(f"http://x/echo/events?token={TOKEN}", json=corpo)
                esiti["giusto da internet"] = r.status_code
            await attendi(lambda: not n_eventi._in_corso)
        check("token: giusto 204, sbagliato o assente 401", list(esiti.values()) == [204, *[401] * 5, 204], esiti)
        check(
            "il token non finisce nei log né nella descrizione dell'endpoint",
            not log.con(TOKEN) and TOKEN not in n_eventi.descrizione() and "con token" in n_eventi.descrizione(),
            log.righe,
        )
    finally:
        n_eventi.ECHO_EVENTI_TOKEN = ""


async def _registro(http, manda):
    corpi = {
        "non JSON": b"ciao",
        "vuoto": b"",
        "non UTF-8": b'{"echo": "\xff"}',
        "annidato": b"[" * 60_000,
        "elenco": b"[1]",
        "testo": b'"ciao"',
        "null": b"null",
        "oggetto vuoto": b"{}",
        "troppo grande": json.dumps({"x": "a" * n_eventi.MAX_BYTE}).encode(),
    }
    esiti = {n: (await http.post(EVENTI, content=c)).status_code for n, c in corpi.items()}
    check("corpi non validi: 400, oltre 64 KB: 413", list(esiti.values()) == [400] * 7 + [204, 413], esiti)

    segreto = "chiama il dottor Rossi"
    with Righe() as log:
        codici = [
            await manda(echo=ECHO, type="novità", event="mai vista", text=segreto, altro={"a": [1]}),
            await manda(echo=ECHO, type="action", service="notify.x\nFALSA RIGA", data={"m": segreto}),
            await manda(echo=["strano"], type={"a": 1}, event=7),
        ]
    ignorati = log.con("senza gestore")
    check(
        "eventi sconosciuti: accettati, una riga nel log senza il contenuto",
        codici == [204] * 3 and len(ignorati) == 3 and not log.con(segreto) and not any("\n" in r for r in ignorati),
        (codici, log.righe),
    )

    chiamate = len(mocks.BRIDGE["calls"])
    with Righe() as log:
        for suono in ("smoke_or_co_alarm", "glass_break", "dog_bark"):
            await manda(echo=ECHO, type="event", entity="sound", event=suono)
        for entity, event in (("button", "action"), ("button", "volume_up_hold"), ("wake_word", "near_miss")):
            await manda(echo=ECHO, type="event", entity=entity, event=event)
    check(
        "allarmi: solo un avviso nel log, nessuna notifica",
        len(log.con("WARNING", "ALLARME")) == 2
        and len(log.con("ALLARME", ECHO, "vetro rotto")) == 1
        and len(mocks.BRIDGE["calls"]) == chiamate,
        log.righe,
    )
    check("pulsanti e wake word: niente nel log normale", not log.con("button") and not log.con("wake_word"), log.righe)

    @n_eventi.gestore(("prova", "rotto"))
    async def _rotto(evento):
        raise RuntimeError("gestore rotto")

    lento = asyncio.Event()

    @n_eventi.gestore(("prova", "lento"))
    async def _lento(evento):
        await lento.wait()

    with Righe() as log:
        codice = await manda(echo=ECHO, type="prova", event="rotto")
    vivo = (await http.get(BASE + "/health")).status_code
    check(
        "errore in un gestore: nel log, il server continua",
        codice == 204 and vivo == 200 and len(log.con("ERROR", "gestore rotto")) == 1,
        (codice, vivo, log.righe),
    )
    t0 = time.monotonic()
    codici = [(await http.post(EVENTI, json={"type": "prova", "event": "lento"})).status_code for _ in range(51)]
    durata = time.monotonic() - t0
    lento.set()
    await attendi(lambda: not n_eventi._in_corso)
    check(
        "la risposta non aspetta il lavoro; oltre 50 eventi insieme si rifiuta",
        codici == [204] * 50 + [503] and durata < 3,
        (codici[-3:], durata),
    )
    for nome in ("rotto", "lento"):
        n_eventi._GESTORI.pop(("prova", nome))


async def _musica(call, manda):
    """Senza il monitor: quello che succede dipende solo dagli eventi."""
    L, B, YT = t_musica.LETTORE, mocks.BRIDGE, t_musica.LETTORE.yt
    if L._monitor:
        L._monitor.cancel()
    L.avvia_monitor = lambda: None

    def comandi():
        return [c[1] for c in B["calls"] if c[0] == "music"]

    def avvii(da=0):
        return [c["url"][-15:-4][0] for c in comandi()[da:] if c.get("action") == "play"]

    def finisce(motivo="finished"):
        B["music"].update(state="idle", reason=motivo)

    async def avvia():
        """'queen' e poi i brani simili B, C, D."""
        await call("musica_riproduci", richiesta="queen")
        await attendi(lambda: len(L.coda) >= 4 and L._preparazione is not None and L._preparazione.done())
        return len(comandi())

    evento = {"echo": ECHO, "type": "music", "title": "Bohemian Rhapsody"}
    try:
        n = await avvia()
        finisce()
        await manda(**evento, event="finished")
        check("finished: parte subito il brano successivo", avvii(n) == ["B"] and L.indice == 1, (avvii(n), L.indice))
        await manda(**evento, event="finished")
        check("finished doppio o in ritardo: la coda non avanza", avvii(n) == ["B"] and L.attivo, avvii(n))
        finisce()
        await asyncio.gather(*(manda(**evento, event="finished") for _ in range(4)))
        check("quattro finished insieme: la coda avanza una volta", avvii(n) == ["B", "C"], avvii(n))
        finisce()
        await manda(**evento | {"echo": "Echo Camera"}, event="finished")
        check("finished di un altro Echo: ignorato", avvii(n) == ["B", "C"] and L.attivo, avvii(n))
        B["music"].update(state="playing", url="http://altro.example/x.mp3", start=time.time())
        await manda(**evento, event="finished")
        check("finished mentre suona già altro: non parte nulla", avvii(n) == ["B", "C"], avvii(n))

        n = await avvia()
        B["music"].update(state="paused")
        for da in ("echo", "tool"):
            await manda(**evento, event="paused", by=da)
        await manda(**evento, event="finished")  # in ritardo, di prima della pausa
        check(
            "paused: nessun comando al bridge e la coda resta",
            len(comandi()) == n and L.attivo and L.indice == 0 and len(L.coda) >= 4,
            (comandi()[n:], L.attivo, L.indice),
        )

        n = await avvia()
        B["music"]["start"] -= 3  # al terzo secondo
        await L.backend.stato()
        indirizzi = YT.chiamate.count(("stream", "A" * 11))
        finisce("error")
        await manda(**evento, event="error", error="403 Forbidden")
        riavvio = comandi()[-1]
        check(
            "error: stesso brano con un indirizzo nuovo, dal punto in cui era",
            avvii(n) == ["A"] and riavvio.get("seek") == 3 and YT.chiamate.count(("stream", "A" * 11)) == indirizzi + 1,
            (avvii(n), riavvio),
        )
        await manda(**evento, event="error", error="403 Forbidden")
        check("error doppio: nessun altro tentativo", avvii(n) == ["A"], avvii(n))
        finisce("error")
        await manda(**evento, event="error", error="403 Forbidden")
        check(
            "secondo error: si passa al successivo, dall'inizio",
            avvii(n) == ["A", "B"] and "seek" not in comandi()[-1],
            (avvii(n), comandi()[-1]),
        )
        # l'audio del successivo non si trova: riprovato una volta, ma dall'inizio e non da dov'era il precedente
        n2 = await avvia()
        L.backend.ultima_posizione, L._ritentato = 99.0, True
        originale, YT.stream = YT.stream, _non_disponibile
        L._cache_audio.clear()
        finisce("error")
        await manda(**evento, event="error", error="x")
        YT.stream = originale
        await manda(**evento, event="error", error="x")
        check(
            "audio del successivo trovato al secondo tentativo: parte dall'inizio",
            avvii(n2) == ["B"] and "seek" not in comandi()[-1],
            (avvii(n2), comandi()[-1]),
        )
        n = await avvia()
        for _ in range(8):
            finisce("error")
            await manda(**evento, event="error", error="403 Forbidden")
        check("dopo 3 brani falliti di fila ci si ferma", avvii(n) == list("ABBCC") and not L.attivo, avvii(n))

        n = await avvia()
        originale, YT.stream = YT.stream, _non_disponibile
        L._cache_audio.clear()
        finisce()
        for _ in range(5):
            await manda(**evento, event="finished")
        YT.stream = originale
        check(
            "audio introvabile per 3 brani di fila: ci si ferma", avvii(n) == [] and not L.attivo, (avvii(n), L.attivo)
        )

        n = await avvia()
        L._cache_audio.clear()
        YT.stream = lambda vid: (time.sleep(1), originale(vid))[1]
        finisce()
        await asyncio.gather(manda(**evento, event="finished"), _dopo(0.4, call("musica_controlla", azione="stop")))
        YT.stream = originale
        check("stop mentre si prepara il successivo: non parte", avvii(n) == [] and not L.attivo, avvii(n))

        await call("musica_riproduci", richiesta="queen", simili=False)
        n = len(comandi())
        finisce()
        await manda(**evento, event="finished")
        check("coda finita: nessun comando al bridge", comandi()[n:] == [] and not L.attivo, comandi()[n:])
        await manda(**evento, event="finished")
        check("finished a musica ferma: nessun comando al bridge", comandi()[n:] == [], comandi()[n:])
    finally:
        del L.avvia_monitor
        L.attivo = False
        L.avvia_monitor()


def _non_disponibile(vid):
    raise RuntimeError("Video unavailable")


async def _dopo(secondi, coro):
    await asyncio.sleep(secondi)
    return await coro


def _sleep(secondi):
    """Comando che resta in esecuzione, riconoscibile anche con un'altra suite avviata insieme."""
    return f"sleep {secondi}.{os.getpid()}"


def _vivi(secondi):
    r = subprocess.run(["pgrep", "-fc", f"^{_sleep(secondi)}$"], capture_output=True, text=True)
    return int(r.stdout.strip() or 0)


async def _annullati(call, manda):
    B, P = mocks.BRIDGE, t_term.PROCESSI
    testo_richiesta = "cerca il regalo per Anna"
    interrotta = {"echo": ECHO, "type": "request", "event": "cancelled", "text": testo_richiesta}

    async def avvia(secondi, conversazione, comando="{}"):
        comando = comando.format(_sleep(secondi))
        r = await call(
            "terminale_esegui",
            comando=comando,
            in_background=True,
            avvisa_al_termine=True,
            id_conversazione=conversazione,
        )
        jid = next((jid for jid, j in P.jobs.items() if j["comando"] == comando), None)
        assert jid, testo(r)
        return jid

    def attivi(jobs):
        return [n for n, jid in jobs.items() if P.jobs[jid]["proc"].returncode is None]

    conversazioni = {
        "echo": "echo-cucina-20261226",
        "altro echo": "echo-camera-20261226",
        "chat web": "3f2b8c1e-6f0d-4c57-9a55-0d6f1f4d2a10",
        "sconosciuta": "ricerca-regalo",
        "vecchio": "echo-cucina-20261225",
    }
    avviati = await asyncio.gather(*(avvia(3001 + i, c) for i, c in enumerate(conversazioni.values())))
    jobs = dict(zip(conversazioni, avviati, strict=True))
    P.jobs[jobs["vecchio"]]["avvio"] -= t_term.ANNULLA_ENTRO + 1
    timer, annunci, musica = list(B["timers"]), len(B["announces"]), dict(B["music"])
    with Righe() as log:
        await manda(**interrotta)
    await attendi(lambda: _vivi(3001) == 0, 4)  # chiusa la sandbox, il comando sparisce un istante dopo
    check(
        "cancelled: annullato solo il lavoro recente di quell'Echo",
        attivi(jobs) == ["altro echo", "chat web", "sconosciuta", "vecchio"] and _vivi(3001) == 0 and _vivi(3002) > 0,
        (attivi(jobs), _vivi(3001), _vivi(3002)),
    )
    check("cancelled: il testo della richiesta non finisce nei log", not log.con("regalo per Anna"), log.righe)
    await asyncio.sleep(0.3)
    check(
        "cancelled: nessun annuncio del lavoro annullato; timer e musica restano",
        len(B["announces"]) == annunci and B["timers"] == timer and B["music"] == musica,
        B["announces"][annunci:],
    )
    B["un_solo_echo"] = True
    try:
        await manda(**interrotta | {"echo": "Echo Sconosciuto"})
        prima = attivi(jobs)
        await manda(**interrotta)
        check(
            "un solo Echo: annullato anche il lavoro di origine sconosciuta, mai quello della chat web",
            "sconosciuta" in prima and "sconosciuta" not in attivi(jobs) and "chat web" in attivi(jobs),
            (prima, attivi(jobs)),
        )
        ostinato = await avvia(3010, "ricerca", "trap '' TERM; {} & wait; wait")
        url = t_term.echo_bridge.ECHO_BRIDGE_URL
        t_term.echo_bridge.ECHO_BRIDGE_URL = "http://127.0.0.1:1"
        await manda(**interrotta)
        t_term.echo_bridge.ECHO_BRIDGE_URL = url
        intatto = P.jobs[ostinato]["proc"].returncode is None
        await manda(**interrotta)
        ok = await attendi(lambda: P.jobs[ostinato]["proc"].returncode is not None and _vivi(3010) == 0)
        check(
            "bridge che non risponde: niente annullato; poi chiuso anche se ignora la richiesta",
            intatto and ok,
            intatto,
        )
    finally:
        B["un_solo_echo"] = False
        for jid in jobs.values():
            P.jobs[jid]["annullato"] = True
            P.termina(jid)


async def _primo_piano():
    """notifications/cancelled: il tool si interrompe e il comando non resta in esecuzione."""
    hdr = {"Authorization": "Bearer chiave-test"}
    async with streamablehttp_client(BASE + "/", headers=hdr) as (r, w, _), ClientSession(r, w) as s:
        await s.initialize()

        async def avanzamento(*a):
            pass

        esiti = {}
        for secondi, progresso in ((3021, None), (3022, avanzamento)):
            rid = s._request_id
            chiamata = asyncio.create_task(
                s.call_tool(
                    "terminale_esegui",
                    {"comando": _sleep(secondi), "id_conversazione": "annullata"},
                    progress_callback=progresso,
                )
            )
            partito = await attendi(lambda n=secondi: _vivi(n) > 0)
            await s.send_notification(
                types.ClientNotification(
                    types.CancelledNotification(
                        method="notifications/cancelled", params=types.CancelledNotificationParams(requestId=rid)
                    )
                )
            )
            fermo = await attendi(lambda n=secondi: _vivi(n) == 0, 4)
            esito = (await asyncio.gather(chiamata, return_exceptions=True))[0]
            esiti[secondi] = (partito, fermo, "cancelled" in str(esito))
        check(
            "richiesta annullata dal client: il comando in primo piano viene chiuso, con e senza avanzamento",
            set(esiti.values()) == {(True, True, True)},
            esiti,
        )
