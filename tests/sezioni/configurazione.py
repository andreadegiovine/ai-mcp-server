"""Test end-to-end: area configurazione."""

from comune import (
    DATA,
    ROOT,
    S,
    check,
    os,
    sezione,
    sys,
)


async def esegui(k):
    # --- '--check' non deve creare cartelle (eseguito da root le renderebbe non scrivibili dal servizio) ---
    sezione("configurazione")
    import subprocess as sp

    vuota = S / "mai-creata"
    r = sp.run(
        [sys.executable, str(ROOT / "mcp_server.py"), "--check"],
        env={**os.environ, "DATA_DIR": str(vuota)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    check(
        "--check non crea la cartella dati",
        r.returncode == 0 and "Tool registrati" in r.stdout and not vuota.exists(),
        (r.returncode, r.stdout[-300:], r.stderr[-300:]),
    )
    check("all'avvio la cartella workspace esiste", (DATA / "workspace").is_dir())

    # --- i segreti non finiscono nei log ---
    import logging

    from nucleo.configurazione import logger, maschera_segreti

    righe = []

    class Raccogli(logging.Handler):
        def emit(self, record):
            righe.append(record.getMessage())

    raccoglitore = Raccogli()
    livello = logger.level
    logger.setLevel(logging.INFO)  # sotto pytest il livello predefinito può essere WARNING
    logger.addHandler(raccoglitore)
    try:
        logger.info("[terminale] $ git clone https://x:ghp_ABCDEFGHIJKLMNOPQRSTUV@github.com/a/b")
        logger.info("[terminale] $ curl -H 'Authorization: Bearer abcdefghijklmnop123' http://x?token=zzzzzz")
        logger.info("[terminale] $ echo test-token && mysql --password=segretissima")
    finally:
        logger.removeHandler(raccoglitore)
        logger.setLevel(livello)
    testo_log = "\n".join(righe)
    check(
        "log: token, password e segreti dell'ambiente mascherati",
        all(x not in testo_log for x in ("ghp_ABCD", "abcdefghijklmnop123", "zzzzzz", "segretissima", "test-token"))
        and testo_log.count("***") >= 5,
        testo_log,
    )
    check(
        "log: testo normale invariato",
        maschera_segreti("ls -la /tmp && pip install requests") == "ls -la /tmp && pip install requests",
    )
