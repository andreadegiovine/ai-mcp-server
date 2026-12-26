"""Manutenzione: rotazione dei registri, pulizia periodica dei file vecchi, spazio occupato, versione del codice."""

import asyncio
import contextlib
import json
import os
import shutil
import time
import zipfile
from pathlib import Path

from nucleo.configurazione import BASE_DIR, DATA_DIR, WORKSPACE_DIR, env_int, env_str, logger

REGISTRI_MAX_MB = env_int("REGISTRI_MAX_MB", 5)
REGISTRI_COPIE = env_int("REGISTRI_COPIE", 3)
PULIZIA_GIORNI_PROCESSI = env_int("PULIZIA_GIORNI_PROCESSI", 7)
PULIZIA_GIORNI_SCREENSHOT = env_int("PULIZIA_GIORNI_SCREENSHOT", 30)
PULIZIA_GIORNI_CACHE = env_int("PULIZIA_GIORNI_CACHE", 30)
# Cartelle delle conversazioni senza modifiche da questi giorni: cancellate per intero (0 = mai)
PULIZIA_GIORNI_CONVERSAZIONI = env_int("PULIZIA_GIORNI_CONVERSAZIONI", 90)
PULIZIA_INTERVALLO_ORE = 24
# Copia giornaliera dei dati personali: quante tenerne (0 = nessuna copia) e dove (vuoto = DATA_DIR/backup)
BACKUP_COPIE = env_int("BACKUP_COPIE", 14)
BACKUP_DIR = Path(env_str("BACKUP_DIR") or str(DATA_DIR / "backup")).expanduser()
BACKUP_FILE = ("memoria.json", "rubrica.json", "timers.json", "azioni_programmate.json")


def scrivi_registro(percorso: Path, riga: str) -> None:
    """Aggiunge una riga a un registro, ruotandolo quando supera REGISTRI_MAX_MB (file.1, file.2, ...)."""
    with contextlib.suppress(OSError):
        percorso.parent.mkdir(parents=True, exist_ok=True)
        if percorso.exists() and percorso.stat().st_size > REGISTRI_MAX_MB * 1024 * 1024:
            for n in range(REGISTRI_COPIE - 1, 0, -1):
                vecchio = percorso.with_name(f"{percorso.name}.{n}")
                if vecchio.exists():
                    os.replace(vecchio, percorso.with_name(f"{percorso.name}.{n + 1}"))
            os.replace(percorso, percorso.with_name(f"{percorso.name}.1"))
        with open(percorso, "a", encoding="utf-8") as fh:
            fh.write(riga.rstrip("\n") + "\n")


def _rimuovi_vecchi(cartella: Path, giorni: int, schema: str = "*") -> tuple[int, int]:
    """Cancella i file più vecchi di 'giorni' (data di modifica); ritorna (file rimossi, byte liberati)."""
    if giorni <= 0 or not cartella.is_dir():
        return 0, 0
    limite = time.time() - giorni * 86400
    rimossi = liberati = 0
    for f in cartella.rglob(schema):
        with contextlib.suppress(OSError):
            if f.is_file() and not f.is_symlink() and f.stat().st_mtime < limite:
                dimensione = f.stat().st_size
                f.unlink()
                rimossi += 1
                liberati += dimensione
    return rimossi, liberati


def _ultima_modifica(cartella: Path) -> float:
    """Data dell'ultima modifica di qualunque elemento della cartella (senza seguire i symlink)."""
    ultima = cartella.lstat().st_mtime
    for radice, cartelle, files in os.walk(cartella):
        for nome in cartelle + files:
            with contextlib.suppress(OSError):
                ultima = max(ultima, os.lstat(os.path.join(radice, nome)).st_mtime)
    return ultima


def _pulisci_conversazioni() -> tuple[int, int]:
    """Cancella le cartelle delle conversazioni inattive da PULIZIA_GIORNI_CONVERSAZIONI giorni."""
    if PULIZIA_GIORNI_CONVERSAZIONI <= 0 or not WORKSPACE_DIR.is_dir():
        return 0, 0
    limite = time.time() - PULIZIA_GIORNI_CONVERSAZIONI * 86400
    rimosse = liberati = 0
    for cartella in WORKSPACE_DIR.iterdir():
        if not cartella.is_dir() or cartella.is_symlink() or cartella.name.startswith("."):
            continue
        with contextlib.suppress(OSError):
            if _ultima_modifica(cartella) < limite:
                dimensione = _dimensione(cartella)
                shutil.rmtree(cartella)
                rimosse += 1
                liberati += dimensione
                logger.info(f"Pulizia: rimossa la cartella della conversazione '{cartella.name}' (inattiva)")
    return rimosse, liberati


def pulisci() -> str:
    """Una passata di pulizia; ritorna il resoconto."""
    totale_file = totale_byte = 0
    for cartella, giorni, schema in (
        (DATA_DIR / "jobs", PULIZIA_GIORNI_PROCESSI, "*.log"),
        (DATA_DIR / "home_agente" / ".cache", PULIZIA_GIORNI_CACHE, "*"),
    ):
        n, b = _rimuovi_vecchi(cartella, giorni, schema)
        totale_file, totale_byte = totale_file + n, totale_byte + b
    if WORKSPACE_DIR.is_dir() and PULIZIA_GIORNI_SCREENSHOT > 0:
        for cartella in [WORKSPACE_DIR / "screenshot", *WORKSPACE_DIR.glob("*/screenshot")]:
            n, b = _rimuovi_vecchi(cartella, PULIZIA_GIORNI_SCREENSHOT, "*.png")
            totale_file, totale_byte = totale_file + n, totale_byte + b
    conversazioni, b = _pulisci_conversazioni()
    totale_byte += b
    extra = f", {conversazioni} cartelle di conversazioni inattive" if conversazioni else ""
    return f"Pulizia: rimossi {totale_file} file vecchi{extra}, liberati {totale_byte / 1e6:.1f} MB"


def copia_dati() -> str:
    """Copia di oggi di memoria, rubrica, timer e azioni programmate in un file zip; ritorna il resoconto.

    Un file illeggibile non entra nella copia e ferma la cancellazione di quelle vecchie, che possono averlo buono.
    """
    if BACKUP_COPIE <= 0:
        return ""
    contenuti, rovinati = {}, []
    for nome in BACKUP_FILE:
        try:
            testo = (DATA_DIR / nome).read_bytes()
            json.loads(testo)
            contenuti[nome] = testo
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            rovinati.append(nome)
    if rovinati:
        logger.warning(f"Copia dei dati: {', '.join(rovinati)} non leggibile, escluso; le copie vecchie restano")
    if not contenuti:
        return ""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    destinazione = BACKUP_DIR / f"dati_{time.strftime('%Y-%m-%d')}.zip"
    provvisorio = destinazione.with_suffix(".tmp")
    provvisorio.unlink(missing_ok=True)
    # contiene recapiti e appunti personali: leggibile solo dall'utente del servizio
    with os.fdopen(os.open(provvisorio, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as fh:
        with zipfile.ZipFile(fh, "w", zipfile.ZIP_DEFLATED) as z:
            for nome, testo in contenuti.items():
                z.writestr(nome, testo)
    os.replace(provvisorio, destinazione)
    if not rovinati:
        for vecchia in sorted(BACKUP_DIR.glob("dati_????-??-??.zip"))[:-BACKUP_COPIE]:
            vecchia.unlink(missing_ok=True)
    return f"Copia dei dati personali in {destinazione} ({len(contenuti)} file)"


def _dimensione(percorso: Path) -> int:
    totale = 0
    for radice, _, files in os.walk(percorso):
        for f in files:
            with contextlib.suppress(OSError):
                totale += os.lstat(os.path.join(radice, f)).st_size
    return totale


def spazio_occupato() -> str:
    """Spazio occupato nella cartella dei dati, per sottocartella."""
    if not DATA_DIR.is_dir():
        return f"Cartella dati {DATA_DIR} non ancora creata"
    voci = []
    altro = 0
    for elemento in DATA_DIR.iterdir():
        if elemento.is_dir() and not elemento.is_symlink():
            voci.append((elemento.name, _dimensione(elemento)))
        else:
            with contextlib.suppress(OSError):
                altro += elemento.lstat().st_size
    voci.append(("altri file", altro))
    voci.sort(key=lambda v: -v[1])
    totale = sum(b for _, b in voci)
    dettaglio = ", ".join(f"{nome} {b / 1e6:.1f} MB" for nome, b in voci if b)
    return f"Spazio occupato in {DATA_DIR}: {totale / 1e6:.1f} MB ({dettaglio or 'vuota'})"


async def ciclo_pulizia(extra=None) -> None:
    """Pulizia all'avvio (dopo un minuto) e poi ogni PULIZIA_INTERVALLO_ORE ore. 'extra': funzione aggiuntiva."""
    await asyncio.sleep(60)
    while True:
        try:
            if copia := await asyncio.to_thread(copia_dati):
                logger.info(copia)
        except Exception as e:
            logger.warning(f"Copia dei dati non riuscita: {e}")
        try:
            resoconto = await asyncio.to_thread(pulisci)
            if extra is not None:
                extra()
            logger.info(f"{resoconto}. {await asyncio.to_thread(spazio_occupato)}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"Pulizia periodica non riuscita: {e}")
        await asyncio.sleep(PULIZIA_INTERVALLO_ORE * 3600)


def versione() -> str:
    """Commit del codice in esecuzione, letto da .git senza eseguire git (es. 'main@1a2b3c4')."""
    git = BASE_DIR / ".git"
    try:
        testa = (git / "HEAD").read_text().strip()
        if not testa.startswith("ref: "):
            return testa[:7]
        ref = testa[5:]
        ramo = ref.rsplit("/", 1)[-1]
        file_ref = git / ref
        if file_ref.exists():
            return f"{ramo}@{file_ref.read_text().strip()[:7]}"
        for riga in (git / "packed-refs").read_text().splitlines():
            if riga.endswith(" " + ref):
                return f"{ramo}@{riga.split()[0][:7]}"
    except OSError:
        pass
    return "sconosciuta"
