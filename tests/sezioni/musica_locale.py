"""Test end-to-end: brani scaricati sul server e serviti al bridge in rete locale."""

import os
import time

import httpx
from comune import W, asyncio, check, mocks, sezione, t_musica, testo

import nucleo.brani_locali as n_brani

SERVER = "http://127.0.0.1:18000/musica/"


async def attendi(condizione, secondi=10.0):
    fine = time.monotonic() + secondi
    while not condizione() and time.monotonic() < fine:
        await asyncio.sleep(0.05)
    return condizione()


def file():
    return sorted(f.suffix for f in n_brani.CARTELLA.glob("*")) if n_brani.CARTELLA.is_dir() else []


async def esegui(k):
    sezione("musica_locale")
    await _coda(k.call)
    originale = n_brani.BRANI
    n_brani.BRANI = n_brani.BraniLocali()  # separato da quello del lettore, che cancella i file a musica ferma
    n_brani.BRANI.abilitato = True
    blocco, n_brani.BLOCCO = n_brani.BLOCCO, 200_000
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=20) as http:
            await _download(http)
            await _guasti(http)
            await _a_blocchi(http)
    finally:
        n_brani.BRANI.tieni(())
        n_brani.BRANI, n_brani.BLOCCO = originale, blocco


async def _coda(call):
    """Coda musicale: il bridge legge da questo server, sul disco restano il brano in corso e il successivo."""
    L, B, YT = t_musica.LETTORE, mocks.BRIDGE, t_musica.LETTORE.yt
    for v in "ABCD":
        mocks.CDN[f"{v * 11}.m4a"] = {"dati": os.urandom(700_000)}

    def avvii():
        return [c[1] for c in B["calls"] if c[0] == "music" and c[1].get("action") == "play"]

    await attendi(lambda: not L.attivo)
    L._cache_audio.clear()
    YT.cdn, B["legge"], t_musica.BRANI.abilitato = W + "/cdn", True, True
    await call("musica_riproduci", richiesta="queen")
    primo = avvii()[-1]
    check(
        "brano in corso: il bridge riceve un indirizzo di questo server, senza le intestazioni di YouTube",
        primo["url"].startswith(SERVER) and primo["headers"] == {} and primo["title"] == "Bohemian Rhapsody",
        primo,
    )
    ok = await attendi(lambda: primo["url"] in B["letti"])
    check("brano in corso: letto per intero, senza chiave API", ok and B["letti"][primo["url"]] == _dati("A"))
    ok = await attendi(lambda: file() == [".audio", ".audio"], 4)
    check("brano successivo già scaricato mentre suona il primo", ok and set(L_brani()) == {"A" * 11, "B" * 11}, file())
    ok = await attendi(lambda: len(avvii()) > 1 and avvii()[-1]["url"] != primo["url"], 9)
    secondo = avvii()[-1]["url"]
    ok = ok and await attendi(lambda: secondo in B["letti"])
    richieste = [r for r in mocks.CDN_LOG if r[0].startswith("B")]
    check(
        "passaggio al successivo: suona il file già scaricato",
        ok and B["letti"][secondo] == _dati("B") and len(richieste) == 1,
        (secondo, richieste),
    )
    ok = await attendi(lambda: set(L_brani()) == {"B" * 11, "C" * 11} and file() == [".audio", ".audio"], 4)
    check("il brano finito viene cancellato, quello dopo scaricato", ok, (list(L_brani()), file()))
    await call("musica_controlla", azione="pausa")
    await asyncio.sleep(2.5)
    check("in pausa i file restano", file() == [".audio", ".audio"], file())
    await call("musica_controlla", azione="stop")
    check("allo stop i file vengono cancellati", await attendi(lambda: file() == [], 5), file())

    # il bridge non raggiunge questo server (es. firewall): stesso brano dall'indirizzo originale
    B["legge"] = False
    attesa, t_musica.ATTESA_LETTURA = t_musica.ATTESA_LETTURA, 1
    n = len(avvii())
    await call("musica_riproduci", richiesta="queen")
    ok = await attendi(lambda: len(avvii()) >= n + 2, 6)
    check(
        "bridge che non legge da questo server: si torna da soli all'indirizzo di YouTube",
        ok
        and [a["url"].startswith(SERVER) for a in avvii()[n : n + 2]] == [True, False]
        and avvii()[n + 1]["url"] == f"{W}/cdn/{'A' * 11}.m4a"
        and avvii()[n + 1]["headers"] == {"User-Agent": "yt"}
        and not t_musica.BRANI.attivo,
        avvii()[n:],
    )
    t = testo(await call("musica_controlla", azione="stop"))
    check("stop dopo il ripiego", "interrotta" in t, t)
    t_musica.ATTESA_LETTURA = attesa
    await attendi(lambda: file() == [], 5)
    YT.cdn, t_musica.BRANI.abilitato, t_musica.BRANI._sospeso_fino = "http://cdn.example", False, 0.0
    L._cache_audio.clear()


def L_brani():
    return t_musica.BRANI._brani


def _dati(v):
    return mocks.CDN[f"{v * 11}.m4a"]["dati"]


async def _apri(nome, **opzioni):
    mocks.CDN[nome] = {"dati": os.urandom(600_000), **opzioni}

    async def rinnova():
        return {"url": f"{W}/cdn/{nome}?nuovo=1"}

    return await n_brani.BRANI.apri(nome, {"url": f"{W}/cdn/{nome}", "scaricabile": True}, rinnova)


async def _download(http):
    BR = n_brani.BRANI
    # 600 kB a 300 kB/s: le letture arrivano prima dei dati
    t0 = time.monotonic()
    url = await _apri("lento", velocita=300_000)
    dati = mocks.CDN["lento"]["dati"]
    async with http.stream("GET", url) as r:
        primo = None
        ricevuti = b""
        async for pezzo in r.aiter_raw():
            primo = primo or time.monotonic() - t0
            ricevuti += pezzo
    durata = time.monotonic() - t0
    check(
        "lettura durante il download: comincia subito e aspetta i dati",
        r.status_code == 200 and ricevuti == dati and primo < 0.7 < durata,
        (r.status_code, len(ricevuti), primo, durata),
    )
    richieste = [x[1:] for x in mocks.CDN_LOG if x[0] == "lento"]
    check("download a blocchi", richieste == [(0, 199_999), (200_000, 399_999), (400_000, 599_999)], richieste)

    url = await _apri("salto", velocita=150_000)
    dati = mocks.CDN["salto"]["dati"]
    t0 = time.monotonic()
    r = await http.get(url, headers={"Range": "bytes=590000-"})
    check(
        "salto oltre la parte scaricata: subito dalla sorgente",
        r.status_code == 206
        and r.content == dati[590_000:]
        and r.headers["content-range"] == "bytes 590000-599999/600000"
        and time.monotonic() - t0 < 1.5
        and BR._brani["salto"].stato == n_brani.IN_CORSO,
        (r.status_code, len(r.content), time.monotonic() - t0),
    )
    r = await http.get(url, headers={"Range": "bytes=300000-"})
    check("salto a metà: dalla sorgente e poi dal file", r.content == dati[300_000:], (r.status_code, len(r.content)))
    r = await http.get(url, headers={"Range": "bytes=600000-"})
    check("intervallo oltre la fine: 416", r.status_code == 416, r.status_code)
    await BR.attendi("salto")
    n = len(mocks.CDN_LOG)
    r = await http.get(url, headers={"Range": "bytes=450000-"})
    check(
        "a download finito: solo dal disco",
        r.status_code == 206 and r.content == dati[450_000:] and len(mocks.CDN_LOG) == n,
        (r.status_code, len(r.content)),
    )
    r = await http.head(url)
    check("HEAD con la dimensione", r.status_code == 200 and r.headers["content-length"] == "600000", r.headers)
    codici = [(await http.get(SERVER + t)).status_code for t in ("x" * 32, "..%2F..%2Fconfig", "x")]
    check("token sconosciuto o percorso: 404", set(codici) == {404}, codici)
    check("il resto del server chiede ancora la chiave", (await http.get(SERVER[:-7])).status_code == 401)

    BR.tieni(["salto"])
    check("un solo file dopo la pulizia", file() == [".audio"], file())
    (n_brani.CARTELLA / "resto.parte").write_bytes(b"x")
    n_brani.BRANI = BraniRiavviati = n_brani.BraniLocali()
    BraniRiavviati.pulisci(avvio=True)
    r = await http.get(url, headers={"Range": "bytes=100-199"})
    check(
        "dopo un riavvio: un brano completo resta leggibile, quelli a metà si cancellano",
        r.content == dati[100:200] and file() == [".audio"],
        (r.status_code, file()),
    )
    os.utime(next(n_brani.CARTELLA.glob("*.audio")), (0, 0))
    BraniRiavviati.pulisci(avvio=True)
    check("file vecchi cancellati", file() == [] and (await http.get(url)).status_code == 404, file())
    n_brani.BRANI = BR
    BR.tieni(())


async def _guasti(http):
    BR = n_brani.BRANI
    url = await _apri("cade", cade=[90_000, 90_001, 330_000])
    r = await http.get(url)
    check(
        "connessione caduta: il download riprende da dove era arrivato",
        r.content == mocks.CDN["cade"]["dati"] and BR._brani["cade"].stato == n_brani.COMPLETO,
        (len(r.content), BR._brani["cade"].stato),
    )
    tentativi, n_brani.TENTATIVI = n_brani.TENTATIVI, 1
    url = await _apri("muore", muore=250_000)
    try:
        r = await http.get(url)
        esito = f"completo: {len(r.content)}"
    except httpx.HTTPError as e:
        esito = type(e).__name__
    check("sorgente persa a metà: errore, mai un brano che sembra finito", esito == "RemoteProtocolError", esito)
    url2 = await _apri("muore")
    r = await http.get(url2)
    check("brano fallito: la volta dopo si riscarica", url2 != url and r.content == mocks.CDN["muore"]["dati"], url2)
    n_brani.TENTATIVI = tentativi

    url = await _apri("senza_range", range=False, velocita=600_000)
    r = await http.get(url, headers={"Range": "bytes=500000-"})
    check(
        "sorgente senza Range: la lettura più avanti aspetta il download",
        r.content == mocks.CDN["senza_range"]["dati"][500_000:],
        (r.status_code, len(r.content)),
    )
    massimo, n_brani.MUSICA_MAX_MB = n_brani.MUSICA_MAX_MB, 0
    esiti = {"troppo grande e senza Range": await _apri("grande", range=False)}
    n_brani.MUSICA_MAX_MB = massimo
    esiti["403"] = await _apri("vietato", stato=403)
    esiti["dimensione ignota"] = await _apri("ignota", range=False, lunghezza=False)
    esiti["elenco HLS"] = await _apri("hls", tipo="application/vnd.apple.mpegurl")
    esiti["diretta"] = await BR.apri("diretta", {"url": W + "/cdn/cade", "scaricabile": False})
    check("brano non scaricabile: si usa l'indirizzo originale", set(esiti.values()) == {None}, esiti)
    BR.tieni(())
    check("nessun file rimasto", file() == [], file())
    fisso, n_brani.MUSICA_URL_LOCALE = n_brani.MUSICA_URL_LOCALE, "http://192.168.1.20:8000"
    basi = [n_brani.indirizzo_base()]
    n_brani.MUSICA_URL_LOCALE = fisso
    basi.append(n_brani.indirizzo_base())
    check(
        "indirizzo locale: ricavato o impostato", basi == ["http://192.168.1.20:8000", "http://127.0.0.1:18000"], basi
    )


async def _a_blocchi(http):
    """Brani troppo grandi per il disco: passano dal server a blocchi, senza connessioni che restano aperte."""
    BR = n_brani.BRANI
    prima = n_brani.MUSICA_MAX_MB, n_brani.BLOCCO_DIRETTO, n_brani.ATTESA_SORGENTE
    n_brani.MUSICA_MAX_MB, n_brani.BLOCCO_DIRETTO, n_brani.ATTESA_SORGENTE = 0, 100_000, 0.5

    async def leggi(nome, da=0, **opzioni):
        n = len(mocks.CDN_LOG)
        url = await _apri(nome, **opzioni)
        r = await http.get(url, headers={"Range": f"bytes={da}-"} if da else {})
        intero = r.content == mocks.CDN[nome]["dati"][da:]
        return intero and BR.modo(nome).endswith("a blocchi"), [x[1:] for x in mocks.CDN_LOG[n:]]

    ok, richieste = await leggi("quattro_ore")
    attese = [(i, i + 99_999) for i in range(0, 600_000, 100_000)]
    check(
        "brano oltre il limite: passa a blocchi, non dalla lettura diretta", ok and richieste[1:] == attese, richieste
    )
    check("brano a blocchi: niente sul disco", file() == [], file())
    ok, richieste = await leggi("ripresa", da=350_000)
    check("brano a blocchi: ripresa e salti dal punto giusto", ok and richieste[1] == (350_000, 449_999), richieste)

    url = await _apri("a_ritmo")
    n = len(mocks.CDN_LOG)
    async with http.stream("GET", url) as r:
        async for _ in r.aiter_raw():
            break
        await asyncio.sleep(0.5)
        aperte = mocks.CDN["a_ritmo"].get("aperte")
    check(
        "chi legge piano non tiene aperta la connessione alla sorgente", aperte == 0 and len(mocks.CDN_LOG) > n, aperte
    )

    ok, richieste = await leggi("si_ferma", ferma=[250_000])
    check("sorgente che si blocca senza chiudere: il blocco viene richiesto di nuovo", ok, richieste)
    ok, richieste = await leggi("cade_a_blocchi", cade=[420_000])
    check("sorgente che chiude: si riprende dal byte mancante", ok and (420_000, 519_999) in richieste, richieste)
    ok, richieste = await leggi("scade", scade=300_000)
    check("indirizzo scaduto a metà: rinnovato senza fermare il brano", ok, richieste)
    n_brani.MUSICA_MAX_MB = prima[0]
    spazio, n_brani.SPAZIO_LIBERO_MINIMO = n_brani.SPAZIO_LIBERO_MINIMO, 1 << 60
    ok, richieste = await leggi("disco_pieno")
    n_brani.SPAZIO_LIBERO_MINIMO = spazio
    check("poco spazio sul disco: passa a blocchi", ok and file() == [], (richieste, file()))

    url = await _apri("occupata", occupata=True, velocita=600_000)
    t0 = time.monotonic()
    r = await http.get(url, headers={"Range": "bytes=590000-"})
    durata = time.monotonic() - t0
    check(
        "sorgente che rifiuta una seconda connessione: si aspetta il download senza insistere",
        r.content == mocks.CDN["occupata"]["dati"][590_000:] and durata < 2.5,
        (len(r.content), durata),
    )
    n_brani.MUSICA_MAX_MB, n_brani.BLOCCO_DIRETTO, n_brani.ATTESA_SORGENTE = prima
    BR.tieni(())
