"""Strumenti: lettura (anche documenti), scrittura, modifica, elenco e ricerca dei file del workspace."""

import asyncio
import contextlib
import os
import time
from pathlib import Path

import regex as modulo_regex
from mcp.server.fastmcp import Context

from nucleo.avanzamento import avanza
from nucleo.configurazione import WORKSPACE_DIR, env_int
from nucleo.server import UserError, tool
from nucleo.workspace import IdConversazione, cartella_lavoro, percorso_workspace, relativo
from tools.lettura_documenti import NOMI_TIPI, estrai_testo_documento, tipo_documento

# Lunghezza massima del testo restituito da file_leggi in una volta (i modelli locali hanno un contesto piccolo)
FILE_LEGGI_MAX_CARATTERI = env_int("FILE_LEGGI_MAX_CARATTERI", 16000)
# Tempo massimo di una ricerca con file_cerca: un'espressione regolare sfortunata può non finire mai
CERCA_MAX_SECONDI = 30


def _controlla_filtro(filtro: str) -> str:
    """Il filtro è un glob dentro la cartella: niente percorsi assoluti o '..'."""
    filtro = (filtro or "*").strip() or "*"
    if filtro.startswith(("/", "~")) or ".." in filtro.replace("\\", "/").split("/"):
        raise UserError(f"Filtro non valido: '{filtro}'. Usa un filtro come '*.py' o '**/*.md'.")
    return filtro


class _TempoScaduto(Exception):
    pass


def _corrisponde(rx, riga: str, scadenza: float) -> bool:
    """Come rx.search, ma entro la scadenza; concurrent=True lascia lavorare il resto del server nel frattempo."""
    try:
        return bool(rx.search(riga, timeout=max(0.001, scadenza - time.monotonic()), concurrent=True))
    except TimeoutError:  # è anche un OSError: qui non va confuso con un file illeggibile
        raise _TempoScaduto from None


def _dentro(p: Path, radice: Path) -> bool:
    """False per i collegamenti che portano fuori dalla cartella di lavoro."""
    reale = Path(os.path.realpath(p))
    return reale == radice or radice in reale.parents


@tool(
    "file_leggi",
    title="Leggi file",
    description=(
        "Legge un file del workspace con numeri di riga. Oltre ai file di testo e al codice estrae il testo da "
        "documenti: PDF (con OCR per quelli scansionati, se disponibile), Word (.docx, .doc), Excel (.xlsx, .xls), "
        "PowerPoint (.pptx, .ppt), LibreOffice (.odt, .ods, .odp), RTF, EPUB, email (.eml), immagini (OCR) e "
        "archivi zip/tar (elenco dei file). Per file lunghi usa da_riga e num_righe."
        " Lavora nella cartella della conversazione (id_conversazione)."
    ),
    group="terminal",
    read_only=True,
    annunci=[
        "Leggo il file…",
        "Apro il file e leggo…",
        "Consulto il documento…",
        "Estraggo il contenuto…",
        "Leggo il contenuto…",
    ],
    avanzamento="Apro il file…",
)
async def file_leggi(
    percorso: str,
    da_riga: int = 1,
    num_righe: int = 150,
    id_conversazione: IdConversazione = None,
    ctx: Context | None = None,
) -> str:
    p = percorso_workspace(percorso, cartella_lavoro(id_conversazione))
    intestazione, righe = await asyncio.to_thread(_righe_file, p, percorso)
    if righe is None:
        return intestazione
    inizio = max(1, int(da_riga or 1))
    num = max(1, min(int(num_righe or 150), 1000))
    sel, lunghezza = [], 0
    for r in righe[inizio - 1 : inizio - 1 + num]:
        lunghezza += min(len(r), 500) + 8
        if sel and lunghezza > FILE_LEGGI_MAX_CARATTERI:
            break  # risposta già lunga: il resto con da_riga
        sel.append(r)
    corpo = "\n".join(f"{i:>5}  {r[:500]}" + (" […]" if len(r) > 500 else "") for i, r in enumerate(sel, inizio))
    fine = inizio + len(sel) - 1
    nota = f"\n[righe {inizio}-{fine} di {len(righe)}]" + (
        f" — continua con da_riga={fine + 1}" if fine < len(righe) else ""
    )
    return intestazione + corpo + nota


def _righe_file(p, percorso: str) -> tuple[str, list[str] | None]:
    """(intestazione, righe) di un file di testo o del testo estratto da un documento; righe None = solo messaggio."""
    if not p.is_file():
        raise UserError(f"File non trovato: {percorso}")
    if p.stat().st_size > 50 * 1024 * 1024:
        raise UserError("File troppo grande (>50MB): usa terminale_esegui con head/tail/grep.")
    with open(p, "rb") as fh:
        inizio_file = fh.read(8192)
    tipo = tipo_documento(p, inizio_file)
    if tipo:
        testo = estrai_testo_documento(p, tipo)
        intestazione = f"[{NOMI_TIPI[tipo].capitalize()}: {p.name} — testo estratto]\n"
        if not testo.strip():
            return intestazione + "Nessun testo estraibile.", None
        return intestazione, testo.splitlines()
    if b"\x00" in inizio_file:
        return (
            f"{percorso}: file binario di {p.stat().st_size} byte in un formato non supportato "
            f"(per le immagini usa vedi_immagine).",
            None,
        )
    return "", p.read_bytes().decode("utf-8", "replace").splitlines()


@tool(
    "file_scrivi",
    title="Scrivi file",
    description=(
        "Crea o sovrascrive un file di testo nel workspace (crea le cartelle mancanti). Con aggiungi=true accoda "
        "al file esistente. Lavora nella cartella della conversazione (id_conversazione)."
    ),
    group="terminal",
    destructive=True,
    annunci=[
        "Scrivo il file…",
        "Salvo il file…",
        "Scrivo il contenuto…",
        "Creo il documento…",
        "Salvo il documento…",
    ],
)
async def file_scrivi(
    percorso: str, contenuto: str, aggiungi: bool = False, id_conversazione: IdConversazione = None
) -> str:
    base = cartella_lavoro(id_conversazione)
    p = percorso_workspace(percorso, base)

    def _scrivi() -> bool:
        if p.is_dir():
            raise UserError(f"'{percorso}' è una cartella.")
        p.parent.mkdir(parents=True, exist_ok=True)
        esisteva = p.exists()
        with open(p, "a" if aggiungi else "w", encoding="utf-8") as fh:
            fh.write(contenuto)
        return esisteva

    esisteva = await asyncio.to_thread(_scrivi)
    azione = "Aggiunto a" if aggiungi else ("Sovrascritto" if esisteva else "Creato")
    return f"{azione} {relativo(p, base)} ({len(contenuto)} caratteri, {contenuto.count(chr(10)) + 1} righe)."


@tool(
    "file_modifica",
    title="Modifica file",
    description=(
        "Modifica un file del workspace sostituendo testo_vecchio (che deve comparire esattamente, una sola volta, "
        "spazi inclusi) con testo_nuovo. Con tutte_le_occorrenze=true sostituisce ogni occorrenza. "
        "Leggi prima il file con file_leggi."
        " Lavora nella cartella della conversazione (id_conversazione)."
    ),
    group="terminal",
    destructive=True,
    annunci=[
        "Modifico il file…",
        "Applico la modifica…",
        "Correggo il file…",
        "Aggiorno il contenuto…",
        "Aggiorno il file…",
    ],
)
async def file_modifica(
    percorso: str,
    testo_vecchio: str,
    testo_nuovo: str,
    tutte_le_occorrenze: bool = False,
    id_conversazione: IdConversazione = None,
) -> str:
    base = cartella_lavoro(id_conversazione)
    p = percorso_workspace(percorso, base)
    if not testo_vecchio:
        raise UserError("testo_vecchio non può essere vuoto.")
    if not await asyncio.to_thread(p.is_file):
        raise UserError(f"File non trovato: {percorso}")
    dati = await asyncio.to_thread(p.read_bytes)
    if b"\x00" in dati:
        raise UserError(f"{percorso} non è un file di testo.")
    try:
        contenuto, codifica = dati.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        contenuto, codifica = dati.decode("latin-1"), "latin-1"  # conserva ogni byte che non si modifica
    if "\r\n" in contenuto and testo_vecchio not in contenuto:  # file Windows: gli a capo restano i suoi
        testo_vecchio, testo_nuovo = (modulo_regex.sub("\r?\n", "\r\n", t) for t in (testo_vecchio, testo_nuovo))
    elif "\r\n" in contenuto and "\n" not in contenuto.replace("\r\n", ""):
        testo_nuovo = modulo_regex.sub("\r?\n", "\r\n", testo_nuovo)
    n = contenuto.count(testo_vecchio)
    if n == 0:
        raise UserError("testo_vecchio non trovato nel file (controlla spazi e a capo; rileggi con file_leggi).")
    if n > 1 and not tutte_le_occorrenze:
        raise UserError(
            f"testo_vecchio compare {n} volte: aggiungi contesto per renderlo unico o usa tutte_le_occorrenze=true."
        )
    nuovo = (
        contenuto.replace(testo_vecchio, testo_nuovo)
        if tutte_le_occorrenze
        else contenuto.replace(testo_vecchio, testo_nuovo, 1)
    )
    try:
        nuovi_dati = nuovo.encode(codifica)
    except UnicodeEncodeError:
        raise UserError(
            f"{percorso} non è in UTF-8: il testo nuovo contiene caratteri che non può contenere."
        ) from None
    await asyncio.to_thread(p.write_bytes, nuovi_dati)
    riga = contenuto[: contenuto.index(testo_vecchio)].count("\n") + 1
    quante = n if tutte_le_occorrenze else 1
    return f"Modificato {relativo(p, base)}: {quante} sostituzione/i (prima alla riga {riga})."


async def _elenca_file(percorso: str, pattern: str, id_conversazione: str | None) -> str:
    radice = cartella_lavoro(id_conversazione)
    base = percorso_workspace(percorso, radice)
    pattern = _controlla_filtro(pattern)

    def _elenca() -> list[str]:
        if not base.is_dir():
            raise UserError(f"Cartella non trovata: {percorso}")
        voci = []
        for p in sorted(base.glob(pattern)):
            if any(x in (".git", "__pycache__", "node_modules", ".tmp") for x in p.relative_to(base).parts[:-1]):
                continue
            rel = relativo(p, radice)
            if not _dentro(p, radice):
                voci.append(f"   {rel}  (collegamento fuori dalla cartella: non accessibile)")
            elif p.is_dir():
                voci.append(f"{rel}/")
            else:
                with contextlib.suppress(OSError):
                    voci.append(f"   {rel}  ({p.stat().st_size / 1024:.1f} KB)")
            if len(voci) >= 500:
                voci.append("[... elenco troncato a 500 voci ...]")
                break
        return voci

    voci = await asyncio.to_thread(_elenca)
    nome_radice = "Workspace" if radice == WORKSPACE_DIR else f"Cartella della conversazione {radice.name}"
    return f"{nome_radice}/{relativo(base, radice)} — {len(voci)} voci:\n" + ("\n".join(voci) or "(vuota)")


@tool(
    "file_cerca",
    title="Cerca nei file",
    description=(
        "Cerca un'espressione regolare nel contenuto dei file del workspace (come grep -rn), in tutte le "
        "sottocartelle di 'percorso'; 'filtro_file' è un glob (es. '*.py'). Senza 'regex' elenca invece file e "
        "cartelle di 'percorso' con la dimensione: 'filtro_file' es. '*.py', o '**/*.md' per le sottocartelle. "
        "Lavora nella cartella della conversazione (id_conversazione)."
    ),
    group="terminal",
    read_only=True,
    annunci=[
        "Cerco nei file…",
        "Do un'occhiata alle cartelle…",
        "Setaccio i file…",
        "Cerco nelle cartelle…",
        "Scorro i file alla ricerca…",
    ],
    avanzamento="Cerco nei file…",
)
async def file_cerca(
    regex: str = "",
    percorso: str = ".",
    filtro_file: str = "*",
    ignora_maiuscole: bool = False,
    id_conversazione: IdConversazione = None,
    ctx: Context | None = None,
) -> str:
    if not regex:
        return await _elenca_file(percorso, filtro_file, id_conversazione)
    radice = cartella_lavoro(id_conversazione)
    base = percorso_workspace(percorso, radice)
    filtro_file = _controlla_filtro(filtro_file)
    try:
        # stessa sintassi del modulo re, ma con un tempo massimo e senza bloccare il resto del server
        rx = modulo_regex.compile(regex, modulo_regex.I if ignora_maiuscole else 0)
    except modulo_regex.error as e:
        raise UserError(f"Regex non valida: {e}")
    scadenza = time.monotonic() + CERCA_MAX_SECONDI

    def _cerca() -> list[str]:
        trovati = []
        files = [base] if base.is_file() else base.rglob(filtro_file)
        esaminati = 0
        for f in files:
            if not f.is_file() or any(x in f.parts for x in (".git", "node_modules", "__pycache__")):
                continue
            if not _dentro(f, radice):
                continue
            esaminati += 1
            avanza(f"Cerco nei file: {esaminati} esaminati, {len(trovati)} corrispondenze", esaminati)
            with contextlib.suppress(OSError):
                if f.stat().st_size > 5 * 1024 * 1024:
                    continue
                with open(f, encoding="utf-8", errors="strict") as fh:
                    try:
                        for n, riga in enumerate(fh, 1):
                            if _corrisponde(rx, riga, scadenza):
                                trovati.append(f"{relativo(f, radice)}:{n}: {riga.rstrip()[:300]}")
                                if len(trovati) >= 200:
                                    return trovati
                    except UnicodeDecodeError:
                        continue
        return trovati

    try:
        trovati = await asyncio.to_thread(_cerca)
    except _TempoScaduto:
        raise UserError(
            f"Ricerca interrotta dopo {CERCA_MAX_SECONDI} secondi: usa un'espressione più semplice, "
            "un 'percorso' più preciso o un 'filtro_file'."
        ) from None
    if not trovati:
        return f"Nessuna corrispondenza per /{regex}/."
    return f"{len(trovati)} corrispondenze{' (limite 200)' if len(trovati) >= 200 else ''}:\n" + "\n".join(trovati)
