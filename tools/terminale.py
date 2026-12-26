"""Strumenti: terminale bash, processi in background ed esecuzione di Python (in sandbox)."""

import asyncio
import contextlib
import os
import re
import secrets
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Literal

from mcp.server.fastmcp import Context

from nucleo import echo_bridge
from nucleo.avanzamento import avanza
from nucleo.configurazione import DATA_DIR, WORKSPACE_DIR, env_int, logger
from nucleo.eventi_echo import gestore, nome_echo
from nucleo.sandbox import comando_da_eseguire, esegui_comando, limiti_processo, prepara_rete, quote_shell
from nucleo.server import UserError, tool
from nucleo.utilita import fmt_durata, normalizza, tronca
from nucleo.workspace import (
    IdConversazione,
    cartella_lavoro,
    env_sicuro,
    percorso_workspace,
    relativo,
    sottocartella,
)

TERMINAL_MAX_OUTPUT = env_int("TERMINAL_MAX_OUTPUT", 12000)
TERMINAL_MAX_TIMEOUT = env_int("TERMINAL_MAX_TIMEOUT", 900)
TERMINAL_MAX_LOG_MB = env_int("TERMINAL_MAX_LOG_MB", 20)
# "Alexa, stop" annulla solo i processi in background avviati da poco: non un lavoro lungo chiesto prima
ANNULLA_ENTRO = 300  # secondi


def _taglia_output(testo: str) -> str:
    return tronca(testo, TERMINAL_MAX_OUTPUT, coda=TERMINAL_MAX_OUTPUT * 2 // 3)


async def _registra_output(proc: asyncio.subprocess.Process, log: Path) -> None:
    """Scrive l'output del processo nel suo log, tenendo al massimo TERMINAL_MAX_LOG_MB (conserva la parte finale)."""
    limite = max(1, TERMINAL_MAX_LOG_MB) * 1024 * 1024
    fh = open(log, "wb")  # noqa: SIM115 - riaperto quando il log viene accorciato
    try:
        while dati := await proc.stdout.read(65536):
            fh.write(dati)
            fh.flush()
            if fh.tell() > limite:
                fh.close()
                coda = log.read_bytes()[-(limite // 2) :]
                fh = open(log, "wb")  # noqa: SIM115
                fh.write(b"[... inizio del log rimosso: troppo lungo ...]\n" + coda)
    finally:
        fh.close()
    await proc.wait()


class GestoreProcessi:
    """Processi in background avviati dal terminale."""

    def __init__(self) -> None:
        self.jobs: dict[str, dict] = {}
        self.cartella = DATA_DIR / "jobs"
        self._avvisi: set[asyncio.Task] = set()

    async def avvia(self, comando: str, cwd: Path, base: Path | None = None, conversazione: str = "") -> str:
        attivi = [j for j in self.jobs.values() if j["proc"].returncode is None]
        if len(attivi) >= 10:
            raise UserError("Troppi processi in background (max 10): terminane qualcuno.")
        jid = secrets.token_hex(3)
        await prepara_rete()
        argomenti = comando_da_eseguire(comando, cwd, base)
        self.cartella.mkdir(parents=True, exist_ok=True)
        log = self.cartella / f"{jid}.log"
        proc = await asyncio.create_subprocess_exec(
            *argomenti,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=env_sicuro(base),
            start_new_session=True,
            preexec_fn=limiti_processo,
        )
        registro = asyncio.get_running_loop().create_task(_registra_output(proc, log))
        self._avvisi.add(registro)
        registro.add_done_callback(self._avvisi.discard)
        self.jobs[jid] = {
            "proc": proc,
            "comando": comando,
            "log": log,
            "avvio": time.time(),
            "cwd": str(cwd),
            "base": str(base or WORKSPACE_DIR),
            "conversazione": conversazione,  # dice da dove arriva la richiesta (vedi _dell_echo)
        }
        return jid

    def avvisa_al_termine(self, jid: str, echo: str = "") -> None:
        """Alla fine del processo lo annuncia sull'Echo (bridge), in background."""

        async def attendi() -> None:
            j = self.jobs.get(jid)
            if j is None:
                return
            codice = await j["proc"].wait()
            if j.get("annullato"):  # l'ha appena fermato l'utente: niente annuncio
                return
            durata = fmt_durata(time.time() - j["avvio"])
            esito = "è terminato correttamente" if codice == 0 else f"è terminato con un errore, codice {codice}"
            await echo_bridge.annuncia(f"Il processo {_nome_vocale(j['comando'])} {esito}, dopo {durata}.", echo)

        task = asyncio.get_running_loop().create_task(attendi())
        self._avvisi.add(task)
        task.add_done_callback(self._avvisi.discard)

    def output(self, jid: str, ultimi: int = 6000) -> str:
        j = self._job(jid)
        dati = j["log"].read_bytes() if j["log"].exists() else b""
        testo = dati.decode("utf-8", "replace")
        return testo[-ultimi:] if len(testo) > ultimi else testo

    def _job(self, jid: str) -> dict:
        if jid not in self.jobs:
            raise UserError(f"Processo '{jid}' sconosciuto.")
        return self.jobs[jid]

    def termina(self, jid: str) -> str:
        j = self._job(jid)
        if j["proc"].returncode is not None:
            return f"Il processo {jid} era già terminato (codice {j['proc'].returncode})."
        with contextlib.suppress(ProcessLookupError):
            os.killpg(j["proc"].pid, signal.SIGTERM)
        return f"Segnale di terminazione inviato al processo {jid}."

    async def annulla_richiesta(self, echo: str) -> list[str]:
        """Richiesta interrotta su un Echo: ferma i processi in background avviati da lì negli ultimi minuti.

        Quelli di cui non si conosce l'origine restano in esecuzione. Ritorna gli id annullati."""
        limite = time.time() - ANNULLA_ENTRO
        recenti = {jid: j for jid, j in self.jobs.items() if j["proc"].returncode is None and j["avvio"] >= limite}
        if not recenti:
            return []
        try:
            echos = await echo_bridge.elenco_echo()
        except echo_bridge.BridgeError as e:
            logger.warning(f"[terminale] richiesta interrotta, ma non so di quale Echo sono i processi: {e}")
            return []
        annullati = []
        for jid, j in recenti.items():
            if j["proc"].returncode is not None:  # finito mentre si chiedeva l'elenco
                continue
            if not _dell_echo(j["conversazione"], echo, echos):
                logger.info(f"[terminale] il processo {jid} non risulta avviato da {echo}: continua")
                continue
            j["annullato"] = True
            self.termina(jid)
            annullati.append(jid)
            logger.info(f"[terminale] processo {jid} annullato: richiesta interrotta su {echo}")
        if annullati:
            await asyncio.gather(*(self._chiudi_del_tutto(jid) for jid in annullati))
        return annullati

    async def _chiudi_del_tutto(self, jid: str, attesa: float = 5) -> None:
        """Un processo che ignora la richiesta di terminare viene chiuso a forza."""
        proc = self.jobs[jid]["proc"]
        try:
            await asyncio.wait_for(proc.wait(), attesa)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)

    def rimuovi_terminati(self, ore: float = 24) -> int:
        """Dimentica i processi terminati da più di 'ore' (i log li cancella la pulizia periodica)."""
        limite = time.time() - ore * 3600
        vecchi = [jid for jid, j in self.jobs.items() if j["proc"].returncode is not None and j["avvio"] < limite]
        for jid in vecchi:
            self.jobs.pop(jid, None)
        return len(vecchi)

    def termina_tutti(self) -> None:
        for task in list(self._avvisi):
            task.cancel()
        for j in self.jobs.values():
            if j["proc"].returncode is None:
                with contextlib.suppress(Exception):
                    os.killpg(j["proc"].pid, signal.SIGKILL)


PROCESSI = GestoreProcessi()

_RE_CHAT_WEB = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def _dell_echo(conversazione: str, echo: str, echos: list[dict]) -> bool:
    """True se un lavoro è stato chiesto da quell'Echo, per quanto si può sapere.

    Il server non riceve il nome dell'Echo insieme alla chiamata: resta l'id della conversazione. Quello di Open
    WebUI è un UUID: non viene da un Echo. Quello del bridge è "<id dell'Echo>-AAAAMMGG". Con un id qualsiasi la
    richiesta si attribuisce all'Echo solo se è l'unico; con più Echo resta sconosciuta."""
    if _RE_CHAT_WEB.match(conversazione):
        return False
    m = re.fullmatch(r"(.+)-\d{8}", conversazione)
    if m:
        for e in echos:
            if normalizza(m[1]) in {normalizza(str(e.get(k) or "")) for k in ("node", "address", "name")} - {""}:
                return e.get("name") == echo
    return len(echos) == 1 and echos[0].get("name") == echo


@gestore(("request", "cancelled"))
async def _richiesta_interrotta(evento: dict) -> None:
    """Richiesta fermata ("Alexa, stop") mentre l'agente lavorava.

    Timer, promemoria, musica e azioni già fatte restano come sono. I tool in primo piano li interrompe già il
    client. Il testo della richiesta non si scrive nei log."""
    await PROCESSI.annulla_richiesta(nome_echo(evento))


def _nome_vocale(comando: str) -> str:
    """Il comando in forma breve da leggere a voce (es. 'npm run build')."""
    primo = comando.strip().split("&&")[-1].split("|")[0].strip()
    parole = [w for w in primo.split() if not w.startswith("-")][:3]
    return " ".join(parole) or "in background"


@tool(
    "terminale_esegui",
    title="Terminale",
    description=(
        "Esegue un comando bash nel workspace dedicato (es. git clone, ls, pip install, python script.py, "
        "grep, curl, compilazioni, test). Ogni chiamata parte da 'cartella' (relativa al workspace): "
        "per comandi in sequenza usa '&&'. Restituisce codice di uscita e output (stdout+stderr). "
        "Per server o comandi molto lunghi usa in_background=true e poi terminale_processi; con "
        "avvisa_al_termine=true (e il bridge Echo) la fine del processo viene annunciata a voce sull'Echo. "
        "Non usare comandi interattivi (usa flag come -y). I comandi girano in una sandbox: vedono solo la "
        "cartella di lavoro e i programmi di sistema, non il resto del server. Non hai permessi di amministratore: "
        "apt e sudo non funzionano. Per Node.js, Python o Go usa ambiente_installa; altri strumenti installali "
        "senza root nella tua home persistente (~/.local/bin è nel PATH, npm install -g e pip in un venv "
        "funzionano e restano installati)."
        " Lavora nella cartella della conversazione (id_conversazione)."
    ),
    group="terminal",
    destructive=True,
    annunci=[
        "Eseguo il comando…",
        "Lancio il comando…",
        "Faccio girare il comando…",
        "Avvio il processo…",
        "Avvio l'esecuzione…",
    ],
    avanzamento="Avvio del comando…",
)
async def terminale_esegui(
    comando: str,
    cartella: str = ".",
    timeout_secondi: int = 120,
    in_background: bool = False,
    avvisa_al_termine: bool = False,
    id_conversazione: IdConversazione = None,
    ctx: Context | None = None,
) -> str:
    if not comando.strip():
        raise UserError("Comando vuoto.")
    base = cartella_lavoro(id_conversazione)
    cwd = percorso_workspace(cartella, base)
    if not cwd.is_dir():
        raise UserError(f"Cartella inesistente: {cartella}")
    logger.info(f"[terminale] ({cwd}) $ {comando}")
    if in_background:
        jid = await PROCESSI.avvia(comando, cwd, base, (id_conversazione or "").strip())
        avviso = ""
        if avvisa_al_termine:
            if echo_bridge.attivo():
                PROCESSI.avvisa_al_termine(jid)
                avviso = "\nAlla fine lo annuncerò sull'Echo."
            else:
                avviso = "\n(Avviso vocale non disponibile: bridge Echo non configurato.)"
        await asyncio.sleep(1.5)
        return (
            f"Avviato in background con id '{jid}'.\nOutput iniziale:\n{PROCESSI.output(jid, 2000) or '(nessuno)'}"
            f"\nUsa terminale_processi(azione='output', id='{jid}') per seguirlo.{avviso}"
        )
    timeout = max(1, min(int(timeout_secondi or 120), TERMINAL_MAX_TIMEOUT))
    avanza("Comando in esecuzione")  # mai l'output: può contenere dati o segreti
    codice, out, durata = await esegui_comando(comando, cwd, timeout, base)
    return (
        f"$ {comando}\n[cartella: {relativo(cwd, base)} · codice uscita: {codice} · {durata:.1f}s]\n\n"
        f"{_taglia_output(out) or '(nessun output)'}"
    )


@tool(
    "terminale_processi",
    title="Processi in background",
    description=(
        "Gestisce i processi avviati con terminale_esegui(in_background=true). azione: 'lista', "
        "'output' (richiede id) o 'termina' (richiede id). Con id_conversazione la lista mostra solo "
        "i processi di quella conversazione."
    ),
    group="terminal",
    annunci=[
        "Controllo i processi…",
        "Vedo cosa gira…",
        "Guardo i processi…",
        "Verifico i processi in background…",
        "Controllo i processi attivi…",
    ],
)
async def terminale_processi(
    azione: Literal["lista", "output", "termina"] = "lista", id: str = "", id_conversazione: IdConversazione = None
) -> str:
    if azione == "lista":
        filtro = cartella_lavoro(id_conversazione)
        jobs = {jid: j for jid, j in PROCESSI.jobs.items() if j.get("base") == str(filtro)}
        if not jobs:
            return "Nessun processo in background."
        righe = []
        for jid, j in jobs.items():
            stato = "in esecuzione" if j["proc"].returncode is None else f"terminato (codice {j['proc'].returncode})"
            righe.append(f"[{jid}] {stato} · da {fmt_durata(time.time() - j['avvio'])} · {j['comando'][:120]}")
        return "\n".join(righe)
    if not id:
        raise UserError("Specifica l'id del processo.")
    if azione == "output":
        j = PROCESSI._job(id)
        stato = "in esecuzione" if j["proc"].returncode is None else f"terminato (codice {j['proc'].returncode})"
        return f"[{id}] {stato}\n\n{PROCESSI.output(id) or '(nessun output)'}"
    return PROCESSI.termina(id)


@tool(
    "esegui_python",
    title="Esegui codice Python",
    description=(
        "Esegue uno script Python (stesso interprete del server, con le librerie installate) nel workspace "
        "e restituisce l'output. Utile per calcoli complessi, analisi dati, conversioni, grafici "
        "(salva i file nel workspace). Usa print() per mostrare i risultati."
        " Lavora nella cartella della conversazione (id_conversazione)."
    ),
    group="terminal",
    destructive=True,
    annunci=[
        "Eseguo lo script…",
        "Eseguo il codice…",
        "Eseguo il Python…",
        "Lancio lo script…",
        "Elaboro i dati…",
    ],
    avanzamento="Avvio del codice Python…",
)
async def esegui_python(
    codice: str, timeout_secondi: int = 60, id_conversazione: IdConversazione = None, ctx: Context | None = None
) -> str:
    base = cartella_lavoro(id_conversazione)
    tmpdir = sottocartella(".tmp", base)
    script = tmpdir / f"snippet_{secrets.token_hex(4)}.py"
    await asyncio.to_thread(script.write_text, codice, encoding="utf-8")
    try:
        timeout = max(1, min(int(timeout_secondi or 60), TERMINAL_MAX_TIMEOUT))
        avanza("Codice Python in esecuzione")
        codice_uscita, out, durata = await esegui_comando(
            f"{quote_shell(sys.executable)} {quote_shell(str(script))}", base, timeout, base
        )
    finally:
        script.unlink(missing_ok=True)
    return f"[codice uscita: {codice_uscita} · {durata:.1f}s]\n{_taglia_output(out) or '(nessun output)'}"
