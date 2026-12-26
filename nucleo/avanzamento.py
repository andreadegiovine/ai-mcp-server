"""
Avanzamento dal vivo dei tool lunghi (notifiche MCP notifications/progress).

Il client che vuole l'avanzamento manda un progressToken con la chiamata: il server risponde allora con
notifiche che il client mostra mentre il tool lavora (es. il proxy di Open WebUI nella riga di stato). Senza
progressToken non si invia nulla.

Uso: il decoratore @tool(..., avanzamento="Avvio della ricerca…") apre l'avanzamento della chiamata e invia il
messaggio iniziale (progress=0); nel tool e nelle funzioni che chiama, anche dentro asyncio.to_thread, basta

    avanza("Scarico la pagina 3 di 10", 3, 10)

Un invio in background:
- manda al massimo una notifica al secondo (nei cicli veloci arriva solo l'ultimo passo);
- se per INTERVALLO_ATTESA secondi non c'è un passo nuovo, ripete il messaggio con il tempo trascorso
  («Comando in esecuzione… 20 s»), così il client sa che il tool sta ancora lavorando;
- tiene progress sempre crescente, come chiede il protocollo, e total solo quando è noto.
Un errore nell'invio viene registrato e ignorato: non fa mai fallire il tool.
"""

import asyncio
import contextlib
import contextvars
import re
import threading
import time

from nucleo.configurazione import logger, maschera_segreti

INTERVALLO_MIN = 1.0  # secondi minimi tra due notifiche
INTERVALLO_ATTESA = 10.0  # senza passi nuovi, una notifica con il tempo trascorso ogni tanti secondi
MAX_CARATTERI = 80
_CONTROLLO = 0.2  # ogni quanto l'invio in background guarda se c'è un passo nuovo

_CORRENTE: contextvars.ContextVar["Avanzamento | None"] = contextvars.ContextVar("avanzamento", default=None)


def pulisci_messaggio(testo: str) -> str:
    """Una riga breve, senza segreti: è quello che il client mostra all'utente."""
    testo = re.sub(r"\s+", " ", maschera_segreti(str(testo or ""))).strip()
    if len(testo) > MAX_CARATTERI:
        testo = testo[: MAX_CARATTERI - 1].rstrip() + "…"
    return testo


class Avanzamento:
    """Avanzamento di una chiamata a un tool: raccoglie i passi e li invia al client con le regole sopra."""

    def __init__(self, ctx, messaggio: str) -> None:
        self.ctx = ctx
        self._lock = threading.Lock()  # avanza() si può chiamare anche dai thread
        self._messaggio = pulisci_messaggio(messaggio)
        self._progress: float | None = None
        self._total: float | None = None
        self._versione = 0  # cresce a ogni passo
        self._versione_inviata = -1
        self._ultimo_progress = -1.0
        self._ultimo_invio = 0.0
        self._inizio = time.monotonic()
        self._task: asyncio.Task | None = None
        self.attivo = True
        self.inviate: list[tuple[float, float | None, str]] = []  # per i log e i test

    def passo(self, messaggio: str, progress: float | None = None, total: float | None = None) -> None:
        if not self.attivo:  # es. un task in background avviato dal tool, che continua dopo la risposta
            return
        with self._lock:
            self._messaggio = pulisci_messaggio(messaggio) or self._messaggio
            self._progress, self._total = progress, total
            self._versione += 1

    def _prossimo_progress(self, richiesto: float | None, total: float | None) -> float:
        """Valore crescente: quello richiesto se è avanti, altrimenti un piccolo passo oltre l'ultimo inviato."""
        if richiesto is not None and richiesto > self._ultimo_progress:
            return float(richiesto)
        incremento = 1.0 if not total else max(float(total) / 1000, 0.001)
        return round(max(self._ultimo_progress, 0.0) + incremento, 3)

    async def _invia(self, messaggio: str, richiesto: float | None, total: float | None) -> None:
        progress = 0.0 if self._ultimo_progress < 0 and richiesto is None else self._prossimo_progress(richiesto, total)
        if total is not None and progress > total:
            total = None  # oltre il totale indicato (es. attesa dopo l'ultimo passo): meglio senza totale
        self._ultimo_progress = progress
        self._ultimo_invio = time.monotonic()
        self.inviate.append((progress, total, messaggio))
        try:
            await self.ctx.report_progress(progress, total, messaggio)
        except Exception as e:  # client disconnesso, stream chiuso...: il tool continua
            logger.debug(f"Avanzamento non inviato ({type(e).__name__}: {e})")

    async def avvia(self) -> None:
        await self._invia(self._messaggio, 0, None)
        self._task = asyncio.create_task(self._ciclo())

    async def _ciclo(self) -> None:
        while self.attivo:
            await asyncio.sleep(_CONTROLLO)
            adesso = time.monotonic()
            with self._lock:
                versione, messaggio = self._versione, self._messaggio
                progress, total = self._progress, self._total
            if versione != self._versione_inviata and adesso - self._ultimo_invio >= INTERVALLO_MIN:
                self._versione_inviata = versione
                await self._invia(messaggio, progress, total)
            elif adesso - self._ultimo_invio >= INTERVALLO_ATTESA:
                secondi = int(round(adesso - self._inizio))
                await self._invia(f"{messaggio.rstrip('.…')}… {secondi} s", None, total)

    async def ferma(self) -> None:
        self.attivo = False
        if self._task is not None:
            self._task.cancel()
            # wait e non await del task: se nel frattempo il client annulla la richiesta, l'annullamento deve passare
            await asyncio.wait([self._task])


def _ha_progress_token(ctx) -> bool:
    try:
        meta = ctx.request_context.meta
        return meta is not None and meta.progressToken is not None
    except Exception:  # fuori da una richiesta MCP (es. chiamata diretta nei test)
        return False


@contextlib.asynccontextmanager
async def segui_avanzamento(ctx, messaggio: str):
    """Apre l'avanzamento di una chiamata (usato dal decoratore @tool): non fa nulla se il client non l'ha chiesto."""
    if ctx is None or not _ha_progress_token(ctx):
        yield None
        return
    a = Avanzamento(ctx, messaggio)
    token = _CORRENTE.set(a)
    try:
        await a.avvia()
        yield a
    finally:
        await a.ferma()
        _CORRENTE.reset(token)


def avanza(messaggio: str, progress: float | None = None, total: float | None = None) -> None:
    """Segnala un passo della chiamata in corso (da codice async o da un thread). Senza avanzamento: nulla."""
    a = _CORRENTE.get()
    if a is not None:
        a.passo(messaggio, progress, total)


def attivo() -> bool:
    """True se il client sta ricevendo l'avanzamento (per evitare lavoro inutile, es. contare i byte)."""
    a = _CORRENTE.get()
    return a is not None and a.attivo
