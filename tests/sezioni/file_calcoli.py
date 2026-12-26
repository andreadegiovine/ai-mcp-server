"""Test end-to-end: area file_calcoli (percorsi confinati, ricerche e calcoli che non bloccano il server)."""

import asyncio
import threading
import time

from comune import DATA, W, check, sezione, testo

import nucleo.esecutori as n_ese
import nucleo.rete as n_rete
import nucleo.server as n_srv
import tools.file_workspace as t_file
from tools.calcolatrice import calcola_espressione


async def esegui(k):
    sezione("file_calcoli")
    conv = "confini"
    ws = DATA / "workspace" / conv
    ws.mkdir(parents=True, exist_ok=True)
    prova_copie()
    altra = DATA / "workspace" / "altra-conv"
    altra.mkdir(exist_ok=True)
    (altra / "privato.txt").write_text("SEGRETO-ALTRA\n")
    (DATA / "segreto.json").write_text('{"token":"SEGRETO-DATI"}\n')
    (ws / "normale.txt").write_text("qui c'è una parola\n")
    (ws / "link.json").symlink_to(DATA / "segreto.json")
    (ws / "cartella").symlink_to(DATA)
    (ws / "interno.txt").symlink_to(ws / "normale.txt")

    async def call(nome, **a):
        return testo(await k.call(nome, id_conversazione=conv, **a))

    t = await call("file_cerca", regex="SEGRETO|parola")
    check(
        "file_cerca: non segue i collegamenti fuori dalla cartella, sì quelli interni",
        "SEGRETO" not in t and "normale.txt:1" in t and "interno.txt:1" in t,
        t,
    )
    t = await call("file_cerca", regex="SEGRETO", percorso="link.json")
    check("file_cerca: collegamento indicato come percorso rifiutato", "non consentito" in t, t)
    esiti = {
        f: await call("file_cerca", regex=r, filtro_file=f)
        for f in ("../altra-conv/*", "../../*", str(DATA) + "/*", "cartella/*", "cartella/*.json")
        for r in ("SEGRETO",)
    }
    check("file_cerca: filtro che esce dalla cartella", not any("SEGRETO-" in t for t in esiti.values()), esiti)
    esiti = {f: await call("file_cerca", filtro_file=f) for f in ("*", "../*", "../../*", "cartella/*")}
    check(
        "elenco dei file: collegamenti esterni segnalati ma non aperti, percorsi esterni rifiutati",
        "fuori dalla cartella" in esiti["*"]
        and "normale.txt" in esiti["*"]
        and "Filtro non valido" in esiti["../*"]
        and "Filtro non valido" in esiti["../../*"]
        and "KB)" not in esiti["cartella/*"],
        esiti,
    )
    t = await call("file_cerca", filtro_file="**/*.txt")
    check("elenco dei file: '**/*.txt' funziona ancora", "normale.txt" in t, t)

    # un file preparato con il nome del download temporaneo non viene seguito
    vittima = DATA / "vittima.txt"
    vittima.write_text("intatto")
    (ws / "lento.bin.part").symlink_to(vittima)
    t = await call("scarica_file", url=W + "/file.bin", percorso_destinazione="lento.bin")
    check(
        "scarica_file: non scrive attraverso un collegamento preparato",
        vittima.read_text() == "intatto" and not (ws / "lento.bin").is_symlink(),
        t,
    )
    check("scarica_file: nessun file temporaneo rimasto", not list(ws.glob(".*.part")), list(ws.iterdir()))
    try:
        await asyncio.to_thread(n_rete.http_get, W + "/articolo", verso_file=ws / "lento.bin.part")
        aperto = True
    except OSError:
        aperto = False
    check("http_get: un collegamento al posto del file di destinazione è rifiutato", not aperto, vittima.read_text())
    (ws / "screenshot").symlink_to(DATA)
    t = await call("screenshot_pagina", url=W + "/articolo")
    check("screenshot: cartella sostituita da un collegamento rifiutata", "non consentito" in t, t)

    # ricerche e calcoli pesanti: il resto del server continua a rispondere
    (ws / "righe.txt").write_text("a" * 60 + "b\n")
    t_file.CERCA_MAX_SECONDI, prima = 1, t_file.CERCA_MAX_SECONDI
    ritardo = 0.0

    async def battito():
        nonlocal ritardo
        while True:
            t0 = time.monotonic()
            await asyncio.sleep(0.02)
            ritardo = max(ritardo, time.monotonic() - t0 - 0.02)

    orologio = asyncio.create_task(battito())
    t0 = time.monotonic()
    t = await call("file_cerca", regex=r"^(a|aa|a?a)+$", filtro_file="righe.txt")
    passato = time.monotonic() - t0
    orologio.cancel()
    t_file.CERCA_MAX_SECONDI = prima
    check(
        "file_cerca: espressione troppo pesante interrotta senza bloccare il server",
        "Ricerca interrotta" in t and passato < 5 and ritardo < 0.5,
        (t, passato, ritardo),
    )
    t = await call("file_cerca", regex="(")
    check("file_cerca: regex non valida", "Regex non valida" in t, t)

    libera = threading.Event()
    blocchi = [asyncio.create_task(asyncio.to_thread(libera.wait, 10)) for _ in range(n_ese.THREAD_STRUMENTI + 5)]
    await asyncio.sleep(0.2)
    t0 = time.monotonic()
    await n_ese.in_thread(n_ese.DISCO_MUSICA, vittima.read_text)
    passato = time.monotonic() - t0
    libera.set()
    await asyncio.gather(*blocchi)
    check("musica: legge i brani anche con tutti gli altri thread occupati", passato < 0.5, passato)

    # file_modifica: gli a capo di Windows e le codifiche diverse restano com'erano
    (ws / "win.txt").write_bytes(b"uno\r\ndue\r\ntre\r\n")
    t = await call("file_modifica", percorso="win.txt", testo_vecchio="uno\ndue", testo_nuovo="1\n2")
    t2 = await call("file_modifica", percorso="win.txt", testo_vecchio="tre", testo_nuovo="3\n4")
    check(
        "file_modifica: a capo di Windows conservati",
        (ws / "win.txt").read_bytes() == b"1\r\n2\r\n3\r\n4\r\n",
        (t, t2, (ws / "win.txt").read_bytes()),
    )
    (ws / "latin.txt").write_bytes("caffè\nprezzo 3\n".encode("latin-1"))
    t = await call("file_modifica", percorso="latin.txt", testo_vecchio="prezzo 3", testo_nuovo="prezzo 4")
    t2 = await call("file_modifica", percorso="latin.txt", testo_vecchio="prezzo 4", testo_nuovo="prezzo 4 €")
    check(
        "file_modifica: file non UTF-8 modificato senza rovinarlo",
        (ws / "latin.txt").read_bytes() == "caffè\nprezzo 4\n".encode("latin-1") and "non è in UTF-8" in t2,
        (t, t2),
    )
    (ws / "bin.dat").write_bytes(b"a\x00b")
    t = await call("file_modifica", percorso="bin.dat", testo_vecchio="a", testo_nuovo="b")
    check("file_modifica: file binario rifiutato", "non è un file di testo" in t, t)

    # un sito che manda un byte ogni tanto non tiene aperto il download all'infinito
    t0 = time.monotonic()
    try:
        await asyncio.to_thread(n_rete.http_get, W + "/goccia.bin", timeout=5, tempo_max=1)
        esito = "finito"
    except n_srv.UserError as e:
        esito = str(e)
    check("http_get: tempo totale limitato", "troppo lento" in esito and time.monotonic() - t0 < 3, esito)

    casi = {
        "3,5*2": 7,
        "1.250,50*2": 2501,
        "1.250.000/2": 625000,
        "200+10%": 220,
        "150-20%": 120,
        "10% di 200": 20,
        "250*15%": 37.5,
        "10%3": 1,
        "log(8,2)": 3,
        "round(3.14159, 2)": 3.14,
        "sqrt(2,25)": 1.5,
        "max(1,5; 1,2)": 1.5,
        "media(1,2,3)": 2,
        "2+3*10%": 2.3,
        "50%": 0.5,
    }
    esiti = {e: calcola_espressione(e) for e in casi}
    check(
        "calcola: virgola decimale, migliaia e percentuali",
        all(abs(esiti[e] - v) < 1e-9 for e, v in casi.items()),
        esiti,
    )
    t0 = time.monotonic()
    t = testo(await k.call("calcola", espressione="comb(300000,150000)"))
    check("calcola: numeri enormi rifiutati subito", "troppo grandi" in t and time.monotonic() - t0 < 1, t)


def prova_copie():
    """Copia giornaliera di memoria, rubrica, timer e azioni programmate."""
    import json
    import zipfile

    import nucleo.manutenzione as n_man

    originali = n_man.DATA_DIR, n_man.BACKUP_DIR, n_man.BACKUP_COPIE
    d = DATA / "prova_copie"
    d.mkdir()
    n_man.DATA_DIR, n_man.BACKUP_DIR, n_man.BACKUP_COPIE = d, d / "backup", 2
    try:
        (d / "memoria.json").write_text(json.dumps(["ricordo"]))
        (d / "rubrica.json").write_text("[]")
        (d / "google_token.json").write_text('{"token": "x"}')
        (d / "backup").mkdir()
        for giorno in ("2026-01-01", "2026-01-02"):
            (d / "backup" / f"dati_{giorno}.zip").write_bytes(b"x")
        (d / "backup" / "mio.zip").write_bytes(b"x")
        n_man.copia_dati()
        copie = sorted(f.name for f in (d / "backup").iterdir())
        oggi = d / "backup" / copie[1]
        with zipfile.ZipFile(oggi) as z:
            nomi, ricordi = sorted(z.namelist()), json.loads(z.read("memoria.json"))
        check(
            "copia dei dati: contenuto giusto, senza token, leggibile solo dal servizio",
            nomi == ["memoria.json", "rubrica.json"] and ricordi == ["ricordo"] and oggi.stat().st_mode & 0o077 == 0,
            (nomi, ricordi, oct(oggi.stat().st_mode)),
        )
        check(
            "copia dei dati: tenute solo le ultime, senza toccare altri file",
            len(copie) == 3 and copie[0] == "dati_2026-01-02.zip" and copie[2] == "mio.zip",
            copie,
        )
        n_man.BACKUP_COPIE = 1
        (d / "memoria.json").write_text("{rotto")
        n_man.copia_dati()
        check(
            "copia dei dati: con un file rovinato le copie vecchie restano",
            (d / "backup" / "dati_2026-01-02.zip").exists(),
        )
        n_man.BACKUP_COPIE = 0
        check("copia dei dati disattivabile", n_man.copia_dati() == "")
    finally:
        n_man.DATA_DIR, n_man.BACKUP_DIR, n_man.BACKUP_COPIE = originali
