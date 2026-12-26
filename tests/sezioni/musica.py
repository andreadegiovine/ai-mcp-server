"""Test end-to-end: area musica."""

import time

from comune import (
    asyncio,
    check,
    mocks,
    sezione,
    t_musica,
    testo,
)


async def esegui(k):
    call = k.call
    # --- Musica sull'Echo (bridge) ---
    sezione("musica")
    B = mocks.BRIDGE
    YT = t_musica.LETTORE.yt
    # il volume è dell'Echo: funziona anche se dall'avvio del server non è mai partita la musica
    check("volume: nessuna musica ancora avviata", t_musica.LETTORE.backend is None, t_musica.LETTORE.backend)
    B["ultimo"] = "Echo Camera"
    t = testo(await call("musica_controlla", azione="volume"))
    check("volume senza musica: letto dall'Echo che ha ricevuto la richiesta", "Il volume è a 3." in t, t)
    t = testo(await call("musica_controlla", azione="alza_volume", valore=2))
    vol = [c[1] for c in B["calls"] if c[0] == "set_volume"]
    check(
        "volume senza musica: alzato sullo stesso Echo",
        "(30% → 50%)" in t and vol and vol[-1] == {"level": 50, "echo": "Echo Camera"},
        (t, vol),
    )
    B["volume_camera"] = None
    n = len(vol)
    t = testo(await call("musica_controlla", azione="alza_volume"))
    vol = [c[1] for c in B["calls"] if c[0] == "set_volume"]
    check("volume non noto: niente modifiche a caso", "non ha comunicato" in t and len(vol) == n, (t, vol))
    t = testo(await call("musica_controlla", azione="volume", valore=3))
    check("volume non noto: il livello esatto si imposta lo stesso", "Volume a 3." in t, t)
    B["ultimo"], B["api_volume"] = "Echo Cucina", False
    t = testo(await call("musica_controlla", azione="volume"))
    check("bridge senza /api/volume e più Echo: non ne sceglie uno a caso", "non ha comunicato" in t, t)
    nome_v = await t_musica.echo_bridge.volume("Echo Camera")
    check("bridge senza /api/volume: volume dall'elenco degli Echo", nome_v == ("Echo Camera", 30), nome_v)
    B["api_volume"] = True
    t = testo(await call("musica_controlla", azione="pausa"))
    check("pausa senza musica: errore chiaro", "Nessuna riproduzione avviata" in t, t)
    t = testo(await call("musica_riproduci", richiesta="queen"))
    check("musica sull'Echo dell'ultima richiesta", "Echo Cucina" in t, t)
    check(
        "musica: frase breve per l'utente",
        "Risposta per l'utente (dilla così, senza aggiungere altro): Ecco Bohemian Rhapsody di Queen." in t,
        t,
    )
    play = [c[1] for c in B["calls"] if c[0] == "music" and c[1].get("action") == "play"]
    check(
        "play con URL diretto, header e titolo",
        play
        and play[-1]["url"] == "http://cdn.example/AAAAAAAAAAA.m4a"
        and play[-1]["headers"] == {"User-Agent": "yt"}
        and play[-1]["title"] == "Bohemian Rhapsody",
        play[-1:],
    )
    check(
        "play con artista, album, durata e copertina per gli Echo con schermo",
        (play[-1].get("artist"), play[-1].get("album"), play[-1].get("duration"), play[-1].get("image"))
        == ("Queen", "A Night at the Opera", 355, "https://img.example/opera.jpg"),
        play[-1:],
    )
    await asyncio.sleep(2.5)
    t = testo(await call("musica_controlla"))
    check(
        "stato: in riproduzione, coda di brani simili senza ripetizioni",
        "in riproduzione" in t and "Simile B" in t and "Simile A" not in t,
        t,
    )
    check(
        "musica: audio del brano successivo preparato in anticipo",
        ("stream", "BBBBBBBBBBB") in YT.chiamate,
        YT.chiamate[-5:],
    )
    await asyncio.sleep(7)  # il bridge finto finisce il brano dopo 5 s
    play = [c[1] for c in B["calls"] if c[0] == "music" and c[1].get("action") == "play"]
    check(
        "brano successivo all'idle, sullo stesso Echo",
        play[-1]["url"] == "http://cdn.example/BBBBBBBBBBB.m4a" and play[-1]["echo"] == "Echo Cucina",
        play[-1:],
    )
    check(
        "copertina di yt-dlp se la ricerca non la dà, niente campi vuoti",
        play[-1].get("image") == "https://img.example/BBBBBBBBBBB.jpg" and "album" not in play[-1],
        play[-1:],
    )
    t = testo(await call("musica_controlla", azione="volume"))
    check("volume letto sulla scala 0-10 (40% = 4)", "Il volume è a 4." in t and "(40%)" in t, t)
    t = testo(await call("musica_controlla", azione="volume", valore=2))
    vol = [c[1] for c in B["calls"] if c[0] == "set_volume"]
    check(
        "volume 2 = 20% sull'Echo via MCP set_volume",
        "4 → 2 su 10 (40% → 20%)" in t and "Volume a 2." in t and vol and vol[-1]["level"] == 20,
        (t, vol),
    )
    t = testo(await call("musica_controlla", azione="alza_volume", valore=3))
    check("alza il volume di 3 = +30%", "(20% → 50%)" in t and "Volume a 5." in t, t)
    t = testo(await call("musica_controlla", azione="volume", valore=20))
    check("volume oltre 10 già in percentuale", "(50% → 20%)" in t, t)
    t = testo(await call("musica_controlla", azione="alza_volume", valore=10))
    check("alza il volume con valore=10: 10 punti, non al massimo", "(20% → 30%)" in t, t)
    t = testo(await call("musica_controlla", azione="abbassa_volume", valore=10))
    check("abbassa il volume con valore=10: 10 punti", "(30% → 20%)" in t, t)
    t = testo(await call("musica_controlla", azione="abbassa_volume"))
    check("abbassa volume di un livello", "(20% → 10%)" in t and "Volume a 1." in t, t)
    check(
        "volume: conversioni 0-10 e arrotondamento",
        t_musica.percentuale_volume(0) == 0
        and t_musica.percentuale_volume(10) == 100
        and t_musica.percentuale_volume(11) == 11
        and t_musica.livello_volume(25) == 3
        and t_musica.livello_volume(24) == 2,
    )
    t = testo(await call("musica_controlla", azione="spegni_tra", valore=30))
    check("spegnimento programmato", "30 min" in t and B["sleep"] == 30, (t, B["sleep"]))
    t = testo(await call("musica_controlla"))
    check("stato musica Echo", "Echo Cucina" in t and "spegnimento tra" in t, t)
    t = testo(await call("musica_controlla", azione="accoda", richiesta="altro"))
    check("aggiungi in coda", "prossimo" in t, t)
    t = testo(await call("musica_controlla", azione="successivo"))
    check("salta al brano in coda", "Bohemian" in t and "Passo al prossimo brano: Bohemian Rhapsody" in t, t)
    await call("musica_controlla", azione="pausa")
    check("pausa sull'Echo", B["music"]["state"] == "paused", B["music"])
    await asyncio.sleep(3)
    check("in pausa niente avanzamento", B["music"]["url"].endswith("AAAAAAAAAAA.m4a"), B["music"])
    t = testo(await call("musica_controlla", azione="stop"))
    check("stop sull'Echo", "interrotta" in t and "Musica fermata." in t and B["music"]["state"] == "idle", t)
    B["ultimo"] = "Echo Camera"
    t = testo(await call("musica_controlla", azione="volume"))
    check("volume a musica ferma: Echo della richiesta, non quello della musica", "(30%)" in t, t)
    B["ultimo"] = "Echo Cucina"
    cerche = sum(1 for c in YT.chiamate if c == ("cerca", "Queen"))
    stream = sum(1 for c in YT.chiamate if c == ("stream", "AAAAAAAAAAA"))
    t = testo(await call("musica_riproduci", richiesta="Queen", echo="camera", simili=False))
    check("musica su un Echo per nome", "Echo Camera" in t, t)
    check(
        "musica: stessa richiesta e stesso brano dalla cache (niente nuova ricerca né nuovo indirizzo audio)",
        sum(1 for c in YT.chiamate if c == ("cerca", "Queen")) == cerche
        and sum(1 for c in YT.chiamate if c == ("stream", "AAAAAAAAAAA")) == stream,
        YT.chiamate[-5:],
    )
    await call("musica_controlla", azione="stop")
    # spegnimento programmato: il bridge ferma da solo la musica (idle, reason "stopped") e la coda non deve ripartire
    L = t_musica.LETTORE

    def avvii():
        return [c[1]["url"][-15:-4] for c in B["calls"] if c[0] == "music" and c[1].get("action") == "play"]

    await call("musica_riproduci", richiesta="queen")
    await asyncio.sleep(2.5)
    n = len(avvii())
    B["music"].update(state="idle", reason="stopped")
    await asyncio.sleep(4.5)
    check(
        "musica fermata dallo spegnimento programmato: non riparte",
        len(avvii()) == n and not L.attivo and B["music"]["state"] == "idle",
        (avvii()[n:], L.attivo),
    )
    B["guasti"] = {f"http://cdn.example/{v * 11}.m4a" for v in "ABCD"}
    await call("musica_riproduci", richiesta="queen")
    for _ in range(80):
        if not L.attivo:
            break
        await asyncio.sleep(0.2)
    check(
        "brani che non si aprono: riprovati una volta e poi saltati, coda chiusa dopo 3 di fila",
        avvii()[n:] == [v * 11 for v in "AABBCC"] and not L.attivo,
        (avvii()[n:], L.attivo),
    )
    B["guasti"] = set()
    stati = {}
    for nome, corpo in {
        "bridge precedente": {"state": "idle"},
        "finito": {"state": "idle", "reason": "finished"},
        "senza motivo": {"state": "idle", "reason": None},
        "pausa": {"state": "paused", "paused_by": "echo"},
    }.items():
        finto = t_musica.BackendEcho("Echo Cucina", YT)

        async def _stato(corpo=corpo):
            return corpo

        finto._stato = _stato
        stati[nome] = await finto.stato()
    check(
        "stato del bridge: motivo dello stop, anche con un bridge che non lo dice",
        stati == {"bridge precedente": "idle", "finito": "finito", "senza motivo": "fermato", "pausa": "paused"},
        stati,
    )
    await _brani_guasti(call, L, YT, B, avvii)
    await _riavvio(call, L, B, avvii)
    t = testo(await call("musica_riproduci", richiesta="x", echo="bagno"))
    check("Echo inesistente", "Nessun Echo" in t and "Echo Cucina" in t, t)

    # parti senza bridge: nomi da dire a voce, scadenza degli URL audio, opzioni di yt-dlp
    B_ = t_musica.Brano
    check(
        "musica: titolo a voce senza etichette e senza artista ripetuto",
        t_musica.nome_brano(B_("x", "Queen - Bohemian Rhapsody (Official Video Remastered)", "Queen"))
        == "Queen - Bohemian Rhapsody"
        and t_musica.nome_brano(B_("x", "Volare [Lyric Video]", "Modugno")) == "Volare di Modugno",
        t_musica.nome_brano(B_("x", "Queen - Bohemian Rhapsody (Official Video Remastered)", "Queen")),
    )
    grande = "https://lh3.googleusercontent.com/abc=w544-h544-l90-rj"
    check(
        "musica: copertina più grande, a 544 px se di YouTube Music",
        t_musica._copertina(
            [
                {"url": "https://lh3.googleusercontent.com/abc=w60-h60-l90-rj", "width": 60},
                {"url": "https://lh3.googleusercontent.com/abc=w120-h120-l90-rj", "width": 120},
            ]
        )
        == grande
        and t_musica._copertina([{"url": "https://i.ytimg.com/vi/x/hq720.jpg?sqp=1", "width": 400}])
        == "https://i.ytimg.com/vi/x/hq720.jpg?sqp=1"
        and t_musica._copertina(None) == "",
    )
    adesso = time.time()
    scade = t_musica._scadenza_audio(f"https://rr1.googlevideo.com/videoplayback?expire={int(adesso + 3600)}&x=1")
    check(
        "musica: URL audio riusato fino a 15 minuti prima della scadenza",
        abs(scade - (adesso + 2700)) < 5 and abs(t_musica._scadenza_audio("http://x/a.m4a") - (adesso + 3600)) < 5,
        scade - adesso,
    )
    if t_musica.yt_dlp is not None:
        opts = t_musica.YouTube._ydl().params
        check(
            "musica: yt-dlp con cache su disco e senza manifest DASH/HLS",
            opts.get("cachedir", "").endswith("yt-dlp")
            and opts.get("youtube_include_dash_manifest") is False
            and opts.get("youtube_include_hls_manifest") is False,
            {k: opts.get(k) for k in ("cachedir", "youtube_include_dash_manifest")},
        )


def _eta(vid):
    raise RuntimeError(f"ERROR: [youtube] {vid}: Sign in to confirm your age. This video may be inappropriate.")


async def _brani_guasti(call, L, YT, B, avvii):
    """Primo risultato non riproducibile, richieste fallite o interrotte mentre suona altro."""
    originale = YT.stream
    n = len(avvii())
    L._cache_audio.clear()
    YT.stream = lambda v: _eta(v) if v.startswith("A") else originale(v)
    t = testo(await call("musica_riproduci", richiesta="queen", simili=False))
    check(
        "primo risultato non riproducibile: parte il secondo",
        avvii()[n:] == ["Z" * 11] and "Ecco Altro di X." in t and "non è riproducibile" in t,
        (avvii()[n:], t),
    )
    YT.stream = _eta
    L._cache_audio.clear()
    t = testo(await call("musica_riproduci", richiesta="queen"))
    stato = testo(await call("musica_controlla"))
    check(
        "nessun risultato riproducibile: motivo in italiano, la musica di prima continua",
        "verifica dell'età" in t and "Sign in" not in t and "«Altro»" in stato and B["music"]["state"] == "playing",
        (t, stato),
    )

    def lento(v):
        time.sleep(0.6)
        return originale(v)

    YT.stream = lento
    richiesta = asyncio.create_task(L.riproduci("queen", "", False))
    await asyncio.sleep(0.3)
    richiesta.cancel()
    await asyncio.gather(richiesta, return_exceptions=True)
    stato = testo(await call("musica_controlla"))
    check(
        "richiesta interrotta durante la preparazione: suona e risulta ancora il brano di prima",
        "«Altro»" in stato and "Bohemian" not in stato and B["music"]["url"].endswith("Z.m4a"),
        stato,
    )
    L._cache_audio.clear()
    richiesta = asyncio.create_task(L.riproduci("queen", "", False))
    await asyncio.sleep(0.3)
    await call("musica_controlla", azione="stop")
    t = await richiesta
    check("stop mentre il brano si prepara: non parte", "annullato" in t and B["music"]["state"] == "idle", t)
    YT.stream = originale
    url, t_musica.echo_bridge.ECHO_BRIDGE_URL = t_musica.echo_bridge.ECHO_BRIDGE_URL, "http://127.0.0.1:1"
    try:
        t = testo(await call("musica_riproduci", richiesta="queen"))
        t2 = testo(await call("musica_controlla", azione="stop"))
    finally:
        t_musica.echo_bridge.ECHO_BRIDGE_URL = url
    check("bridge spento: errore chiaro e nessuna coda a metà", "non raggiungibile" in t and not L.attivo, (t, t2))


async def _riavvio(call, L, B, avvii):
    """Un secondo lettore con lo stesso archivio fa la parte del server riavviato."""
    await call("musica_riproduci", richiesta="queen")
    await asyncio.sleep(2.5)
    L.backend.ultima_posizione = 120.0
    L._salva(subito=True)
    if L._monitor:
        L._monitor.cancel()
    L.attivo = False
    nuovo = t_musica.LettoreMusicale()
    nuovo.yt = L.yt
    await nuovo._ripristina()
    check(
        "riavvio: coda, brano ed Echo ritrovati",
        nuovo.attivo and len(nuovo.coda) >= 4 and nuovo.corrente == L.corrente and nuovo.backend.echo == "Echo Cucina",
        (nuovo.attivo, nuovo.coda[:2], nuovo.backend and nuovo.backend.echo),
    )
    n = len(avvii())
    B["music"].update(state="idle", reason="finished")  # il flusso servito dal vecchio processo si è interrotto
    await nuovo._controlla_avanzamento()
    ripresa = [c[1] for c in B["calls"] if c[0] == "music" and c[1].get("action") == "play"][-1]
    check(
        "riavvio: il brano interrotto riparte da dov'era",
        avvii()[n:] == ["A" * 11] and ripresa.get("seek") == 120,
        (avvii()[n:], ripresa),
    )
    dati = L.archivio.load()
    L.archivio.save({**dati, "salvato": time.time() - 3600})
    tardi = t_musica.LettoreMusicale()
    tardi.yt = L.yt
    await tardi._ripristina()
    check(
        "riavvio dopo un'ora: la coda c'è ma la musica non riparte da sola", tardi.coda and not tardi.attivo, tardi.coda
    )
    L.archivio.path.write_text('{"coda": [{"boh": 1}], "indice": "x"}')
    rotto = t_musica.LettoreMusicale()
    await rotto._ripristina()
    check("coda salvata illeggibile: ignorata", rotto.backend is None and not rotto.coda)
    await call("musica_controlla", azione="stop")
    L.avvia_monitor()
