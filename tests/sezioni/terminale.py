"""Test end-to-end: area terminale."""

import time

from comune import (
    CONV_TEST,
    DATA,
    asyncio,
    check,
    n_sandbox,
    os,
    sezione,
    testo,
)

import nucleo.manutenzione as n_man
import tools.terminale as t_term


async def esegui(k):
    call = k.call
    # --- workspace / terminale ---
    sezione("terminale")
    t = testo(await call("terminale_esegui", comando="echo ciao && pwd && echo $HASS_TOKEN$MCP_API_KEY | wc -c"))
    check(
        "terminale esegue nel workspace, senza segreti in env",
        "ciao" in t and "workspace" in t and "\n1" in t and "codice uscita: 0" in t,
        t,
    )
    t = testo(await call("terminale_esegui", comando="env"))
    visibili = [
        v
        for v in (
            "GITHUB_REPO_AUTORIZZATI",
            "OPENWA_URL",
            "SMTP_USER",
            "ECHO_BRIDGE_URL",
            "DATA_DIR",
            "HASS_URL",
        )
        if v in t
    ]
    check("terminale: nessuna variabile di configurazione del server nell'ambiente", not visibili, visibili)
    import ctypes

    check(
        "processo del server non ispezionabile (/proc/<pid>/environ protetto)",
        ctypes.CDLL(None).prctl(3, 0, 0, 0, 0) == 0,
    )
    t = testo(await call("terminale_esegui", comando="sleep 5", timeout_secondi=1))
    check("terminale timeout", "TIMEOUT" in t, t)
    t = testo(await call("terminale_esegui", comando="ls", cartella="../.."))
    check("terminale cartella fuori workspace bloccata", "fuori dal workspace" in t, t)
    # limiti di risorse
    _, uscita, _ = await n_sandbox.esegui_comando(
        "head -c 5000000 /dev/zero | tr '\\0' 'x'; echo; echo FINE", DATA / "workspace", 30, DATA / "workspace"
    )
    check(
        "limiti: output enorme tenuto in memoria solo in parte (inizio e fine)",
        "byte di output omessi" in uscita and uscita.rstrip().endswith("FINE") and len(uscita) < 1_100_000,
        len(uscita),
    )
    n_sandbox.TERMINAL_MAX_FILE_MB = 1
    try:
        t = testo(
            await call(
                "terminale_esegui",
                comando="dd if=/dev/zero of=grande.bin bs=1M count=3 2>&1 | tail -1; ls -l grande.bin | awk '{print $5}'; rm -f grande.bin",
            )
        )
    finally:
        n_sandbox.TERMINAL_MAX_FILE_MB = 4096
    check("limiti: file più grande di TERMINAL_MAX_FILE_MB non scrivibile", "\n1048576" in t, t)
    t_term.TERMINAL_MAX_LOG_MB = 1
    try:
        t = testo(
            await call(
                "terminale_esegui",
                comando="for i in $(seq 1 30); do head -c 100000 /dev/zero | tr '\\0' 'y'; done; echo; echo ULTIMA",
                in_background=True,
            )
        )
        jid_log = t.split("id '")[1].split("'")[0]
        for _ in range(50):
            await asyncio.sleep(0.1)
            if t_term.PROCESSI.jobs[jid_log]["proc"].returncode is not None:
                break
        await asyncio.sleep(0.3)
        dim_log = t_term.PROCESSI.jobs[jid_log]["log"].stat().st_size
        t = testo(await call("terminale_processi", azione="output", id=jid_log))
    finally:
        t_term.TERMINAL_MAX_LOG_MB = 20
    vecchia = DATA / "workspace" / "chat-vecchia"
    (vecchia / "sotto").mkdir(parents=True, exist_ok=True)
    (vecchia / "sotto" / "f.txt").write_text("x")
    passato = time.time() - 100 * 86400
    for elemento in (vecchia / "sotto" / "f.txt", vecchia / "sotto", vecchia):
        os.utime(elemento, (passato, passato))
    resoconto = await asyncio.to_thread(n_man.pulisci)
    check(
        "pulizia: cartella di una conversazione inattiva da 90 giorni rimossa, le altre restano",
        not vecchia.exists() and (DATA / "workspace" / CONV_TEST).is_dir() and "inattive" in resoconto,
        resoconto,
    )
    check(
        "limiti: log dei processi in background limitato (resta la parte finale)",
        dim_log <= 1024 * 1024 and "ULTIMA" in t,
        (dim_log, t[-200:]),
    )
    t = testo(await call("terminale_esegui", comando="git init -q repo && cd repo && git status | head -1"))
    check("git disponibile", "On branch" in t or "Sul branch" in t, t)
    t = testo(
        await call("terminale_esegui", comando="for i in 1 2 3; do echo riga$i; sleep 1; done", in_background=True)
    )
    jid = t.split("id '")[1].split("'")[0]
    await asyncio.sleep(3.5)
    t = testo(await call("terminale_processi", azione="output", id=jid))
    check("processo background", "riga3" in t and "terminato" in t, t)
    t = testo(await call("terminale_processi", azione="lista"))
    check("lista processi", jid in t, t)
    t = testo(await call("file_scrivi", percorso="prog/app.py", contenuto="def f():\n    return 1\n\nprint(f())\n"))
    check("file_scrivi", "Creato" in t, t)
    t = testo(
        await call("file_modifica", percorso="prog/app.py", testo_vecchio="return 1", testo_nuovo="return 41 + 1")
    )
    check("file_modifica", "Modificato" in t, t)
    t = testo(await call("file_leggi", percorso="prog/app.py"))
    check("file_leggi con numeri riga", "    2      return 41 + 1" in t, t)
    await call("file_scrivi", percorso="lungo.txt", contenuto="\n".join("x" * 600 for _ in range(300)))
    t = testo(await call("file_leggi", percorso="lungo.txt"))
    check(
        "file_leggi limitato (righe tagliate, totale contenuto)",
        "[…]" in t and "continua con da_riga=" in t and len(t) < 20000,
        t[-200:],
    )
    t = testo(await call("file_cerca", regex="return \\d+", filtro_file="*.py"))
    check("file_cerca", "prog/app.py:2" in t, t)
    t = testo(await call("file_cerca", filtro_file="**/*.py"))
    check("file_elenca", "prog/app.py" in t, t)
    t = testo(await call("esegui_python", codice="import math\nprint(math.factorial(20))"))
    check("esegui_python", "2432902008176640000" in t, t)
    t = testo(await call("file_leggi", percorso="/etc/passwd"))
    check("file_leggi fuori workspace bloccato", "fuori dal workspace" in t, t)
    os.symlink("/etc", DATA / "workspace" / CONV_TEST / "link_etc")
    t = testo(await call("file_leggi", percorso="link_etc/passwd"))
    check("symlink verso esterno bloccato", "fuori dal workspace" in t, t)
