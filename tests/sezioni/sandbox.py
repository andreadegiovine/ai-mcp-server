"""Test end-to-end: area sandbox."""

from comune import (
    DATA,
    W,
    asyncio,
    check,
    n_sandbox,
    sezione,
    sys,
    testo,
)


async def esegui(k):
    call = k.call
    # --- sandbox del terminale (bubblewrap) ---
    sezione("sandbox")
    if n_sandbox.sandbox_disponibile()[0]:
        (DATA / "segreto.txt").write_text("PASSWORD-SEGRETA")
        t = testo(
            await call(
                "terminale_esegui",
                comando=f"ls -1 /opt > /tmp/opt.txt 2>&1; echo OPT:$(tr '\\n' ' ' < /tmp/opt.txt); ls /mnt; "
                f"cat {DATA}/segreto.txt; timeout 30 find / -name segreto.txt 2>/dev/null; ls",
            )
        )
        # in /opt possono comparire solo le cartelle dell'interprete Python del server (es. su GitHub Actions)
        ammesse = {q.split("/")[2] for q in (sys.prefix, sys.base_prefix) if q.startswith("/opt/")}
        riga_opt = next((r for r in t.splitlines() if r.startswith("OPT:")), "OPT:")
        voci_opt = set(riga_opt[4:].split()) - {
            "ls:",
            "cannot",
            "access",
            "'/opt':",
            "No",
            "such",
            "file",
            "or",
            "directory",
        }
        check(
            "sandbox: niente /mnt, /opt solo con il Python del server, file fuori dal workspace invisibili",
            "PASSWORD-SEGRETA" not in t and voci_opt <= ammesse and "ls: cannot access '/mnt'" in t and "prog" in t,
            t,
        )
        t = testo(
            await call(
                "terminale_esegui",
                comando="echo fuga > ../fuga.txt; echo dentro > ok.txt; touch /usr/x 2>&1 | head -1",
                id_conversazione="chat-123",
            )
        )
        check(
            "sandbox: scritture solo nella cartella della conversazione",
            not (DATA / "workspace" / "fuga.txt").exists()
            and (DATA / "workspace" / "chat-123" / "ok.txt").exists()
            and "Read-only" in t,
            t,
        )
        t = testo(
            await call(
                "terminale_esegui",
                comando=f"ls {DATA}/workspace/prog 2>&1 | head -1",
                id_conversazione="chat-123",
            )
        )
        check("sandbox: con id_conversazione il resto del workspace non si vede", "No such file" in t, t)
        t = testo(await call("terminale_esegui", comando=f"curl -s {W}/file.bin | wc -c"))
        check("sandbox: rete disponibile tramite il proxy filtrante", "\n1000" in t, t)
        t = testo(
            await call(
                "terminale_esegui",
                comando="curl -sS -m 5 http://192.168.1.1/ ; curl -sS -m 5 http://127.0.0.1:18123/api/ ; echo",
            )
        )
        check(
            "rete separata: router e Home Assistant (rete locale) bloccati dal proxy",
            t.count("Destinazione non consentita") == 2,
            t,
        )
        t = testo(
            await call("terminale_esegui", comando=f"curl -sS -m 5 --noproxy '*' {W}/file.bin | wc -c; echo fine")
        )
        check("rete separata: senza proxy nessuna uscita diretta", "\n0\nfine" in t or "\n0\n" in t, t)
        t = testo(await call("terminale_esegui", comando="sleep 0.2 & wait; echo atteso"))
        check("rete separata: 'wait' non resta appeso all'inoltro del proxy", "atteso" in t, t)
        t = testo(
            await call(
                "esegui_python",
                codice=f"import requests, os; print(os.path.exists({str(DATA / 'segreto.txt')!r}), requests.__name__)",
            )
        )
        check("sandbox: python con le librerie del server, senza accesso fuori", "False requests" in t, t)
        t = testo(await call("terminale_esegui", comando="sleep 30 && echo finito", in_background=True))
        jid = t.split("id '")[1].split("'")[0]
        await call("terminale_processi", azione="termina", id=jid)
        await asyncio.sleep(1)
        t = testo(await call("terminale_processi", azione="output", id=jid))
        check("sandbox: processo in background terminabile", "terminato" in t, t)
        # --- ambienti di sviluppo nella home persistente dell'agente ---
        sezione("ambienti")
        t = testo(await call("ambiente_installa", strumento="node"))
        check("ambienti: Node.js LTS installato senza root", "Installato: node v22.1.0, npm 10.0.0" in t, t)
        t = testo(
            await call(
                "terminale_esegui",
                comando="node --version; echo $NPM_CONFIG_PREFIX; echo $HOME",
                id_conversazione="altra-chat",
            )
        )
        check(
            "ambienti: Node.js disponibile in tutte le conversazioni, npm -g nella home",
            "v22.1.0" in t and "/home/agente/.local" in t and "\n/home/agente" in t,
            t,
        )
        t = testo(await call("ambiente_installa", strumento="node", versione="20"))
        check("ambienti: versione specifica di Node.js", "node v20.5.0" in t, t)
        t = testo(await call("ambiente_installa", strumento="go"))
        check("ambienti: Go", "go version go1.23.0" in t, t)
        t = testo(await call("ambiente_installa", strumento="python", versione="3.12"))
        check("ambienti: Python con uv", "Installato: Python 3.12" in t and "uv venv" in t, t)
        await call("terminale_esegui", comando="echo persistente > ~/nota.txt")
        t = testo(
            await call(
                "terminale_esegui",
                comando="cat ~/nota.txt; ls $WORKSPACE | grep -c home_agente",
                id_conversazione="altra-chat",
            )
        )
        check(
            "ambienti: home persistente e separata dal workspace",
            "persistente" in t and "\n0" in t and (DATA / "home_agente" / "nota.txt").exists(),
            t,
        )
        t = testo(await call("ambiente_installa", strumento="node", versione="22; rm -rf ~"))
        check("ambienti: versione non valida rifiutata", "non valida" in t, t)
    else:
        print("   (bubblewrap non disponibile: test della sandbox saltati)")
    originale_sandbox, originale_modo = n_sandbox.sandbox_disponibile, n_sandbox.TERMINAL_SANDBOX
    n_sandbox.sandbox_disponibile = lambda: (False, "simulata")
    try:
        n_sandbox.TERMINAL_SANDBOX = "obbligatoria"
        t = testo(await call("terminale_esegui", comando="ls /"))
        check("sandbox obbligatoria non disponibile -> terminale bloccato", "richiede la sandbox" in t, t)
        t = testo(await call("esegui_python", codice="print(1)"))
        check("sandbox obbligatoria non disponibile -> python bloccato", "richiede la sandbox" in t, t)
        n_sandbox.TERMINAL_SANDBOX = "auto"
        t = testo(await call("terminale_esegui", comando="ls / | grep -c opt"))
        check("sandbox auto non disponibile -> comando eseguito senza sandbox", "\n1" in t, t)
    finally:
        n_sandbox.sandbox_disponibile, n_sandbox.TERMINAL_SANDBOX = originale_sandbox, originale_modo
