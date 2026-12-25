"""
Brani scaricati sul server e serviti al bridge Echo in rete locale: un rallentamento di internet non ferma la musica.

Il bridge riceve http://<server>:<porta>/musica/<token> al posto dell'indirizzo di YouTube e comincia a leggere mentre
il file si sta ancora scaricando: le letture aspettano i dati che mancano, quelle molto più avanti (salto nel brano,
indice in fondo al file) vengono prese direttamente dalla sorgente. Il link funziona senza chiave API, che il bridge
non ha: lo protegge il token casuale, valido solo finché esiste il file. Se un brano non si può scaricare, il bridge
riceve l'indirizzo originale.

File in DATA_DIR/cache/musica: <token>.parte durante il download, <token>.audio quando è completo. Quelli completi
sopravvivono al riavvio del server, così un brano in pausa si può riprendere.
"""

import asyncio
import contextlib
import os
import re
import secrets
import shutil
import socket
import time
from collections.abc import AsyncIterator, Iterable
from urllib.parse import urlparse

import httpx
from starlette.responses import FileResponse, PlainTextResponse, Response, StreamingResponse

from nucleo.configurazione import DATA_DIR, MCP_PORT, env_bool, env_int, env_str, logger
from nucleo.echo_bridge import ECHO_BRIDGE_URL
from nucleo.server import mcp

MUSICA_DOWNLOAD = env_bool("MUSICA_DOWNLOAD", True)
MUSICA_MAX_MB = env_int("MUSICA_MAX_MB", 200)
# Indirizzo del server per il bridge. Facoltativo: di norma è l'IP con cui il server raggiunge il bridge
MUSICA_URL_LOCALE = env_str("MUSICA_URL_LOCALE").rstrip("/")

PREFISSO_MUSICA = "/musica/"
CARTELLA = DATA_DIR / "cache" / "musica"
BLOCCO = 10 << 20  # YouTube rallenta le richieste più grandi: yt-dlp usa la stessa misura
PEZZO = 64 << 10
MARGINE = 256 << 10  # una lettura più avanti di così rispetto al download va direttamente alla sorgente
SPAZIO_LIBERO_MINIMO = 300 << 20
ATTESA_AVVIO = 5  # secondi per la prima risposta della sorgente, poi si usa l'indirizzo originale
TENTATIVI = 4  # di fila senza ricevere nulla
DURATA_FILE = 12 * 3600
SOSPENSIONE = 6 * 3600

IN_CORSO, COMPLETO, FALLITO = "in corso", "completo", "fallito"


class NonScaricabile(Exception):
    """La sorgente non si può scaricare (o riprendere): inutile riprovare."""


class Interrotto(Exception):
    """Dati mancanti: la sorgente ha risposto con un errore o ha chiuso prima della fine."""


class Scaricamento:
    """Un brano in arrivo: scrive il file e intanto lo fa leggere."""

    def __init__(self, url: str, headers: dict) -> None:
        self.token = secrets.token_urlsafe(24)
        self.url = url
        self.headers = {k: v for k, v in headers.items() if k.lower() not in ("range", "accept-encoding")}
        self.stato = IN_CORSO
        self.totale: int | None = None
        self.scaricati = 0
        self.tipo = "application/octet-stream"
        self.intervalli = True  # la sorgente accetta Range: si può riprendere e leggere più avanti
        self.letture = 0  # richieste ricevute dal bridge
        self.pronto = asyncio.Event()  # dimensione nota: si può cominciare a leggere (o il download è fallito)
        self.finito = asyncio.Event()
        self._novita = asyncio.Event()
        self._task: asyncio.Task | None = None

    @property
    def percorso(self):
        return CARTELLA / f"{self.token}.{'audio' if self.stato == COMPLETO else 'parte'}"

    def avvia(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._scarica())

    def elimina(self) -> None:
        if self._task is not None:
            self._task.cancel()
        for estensione in ("parte", "audio"):  # chi lo sta leggendo ha il file aperto e può finire
            with contextlib.suppress(OSError):
                (CARTELLA / f"{self.token}.{estensione}").unlink()

    # ------------------------------------------------------------ download

    def _segnala(self) -> None:
        novita, self._novita = self._novita, asyncio.Event()
        novita.set()

    @staticmethod
    def _client() -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=httpx.Timeout(15, connect=5), follow_redirects=True)

    def _intestazioni(self, da: int, a: int) -> dict:
        return {**self.headers, "Accept-Encoding": "identity", "Range": f"bytes={da}-{a}"}

    async def _scarica(self) -> None:
        inizio = time.monotonic()
        try:
            CARTELLA.mkdir(parents=True, exist_ok=True)
            parte = self.percorso
            with open(parte, "wb", buffering=0) as f:
                async with self._client() as http:
                    await self._scarica_blocchi(http, f)
            os.replace(parte, parte.with_suffix(".audio"))
            self.stato = COMPLETO
            logger.info(f"[musica] brano scaricato: {self.totale / 1e6:.1f} MB in {time.monotonic() - inizio:.1f}s")
        except Exception as e:
            self.stato = FALLITO
            logger.warning(f"[musica] download del brano non riuscito: {type(e).__name__} {e}")
        finally:
            if self.stato == IN_CORSO:  # annullato
                self.stato = FALLITO
                self.intervalli = False
            self.pronto.set()
            self.finito.set()
            self._segnala()

    async def _scarica_blocchi(self, http: httpx.AsyncClient, f) -> None:
        a_vuoto = 0
        while self.totale is None or self.scaricati < self.totale:
            prima = self.scaricati
            try:
                await self._scarica_blocco(http, f)
            except (httpx.HTTPError, Interrotto):
                a_vuoto = 1 if self.scaricati > prima else a_vuoto + 1
                if self.totale is None or a_vuoto > TENTATIVI:  # mai partito: subito l'indirizzo originale
                    raise
                await asyncio.sleep(0.25 * 2**a_vuoto)

    async def _scarica_blocco(self, http: httpx.AsyncClient, f) -> None:
        prima = self.scaricati
        fine = prima + BLOCCO if self.totale is None else min(prima + BLOCCO, self.totale)
        async with http.stream("GET", self.url, headers=self._intestazioni(prima, fine - 1)) as r:
            totale = self._totale_dichiarato(r)
            if self.totale is None:
                self._controlla_limiti(totale, r)
                self.totale = totale
                self.pronto.set()
            elif totale != self.totale:
                raise NonScaricabile("la sorgente è cambiata durante il download")
            async for pezzo in r.aiter_raw(PEZZO):
                pezzo = pezzo[: self.totale - self.scaricati]
                await asyncio.to_thread(f.write, pezzo)
                self.scaricati += len(pezzo)
                self._segnala()
        if self.scaricati == prima:
            raise Interrotto("la sorgente non ha mandato dati")

    def _totale_dichiarato(self, r: httpx.Response) -> int:
        """Dimensione del file intero secondo la risposta, che deve cominciare da dove siamo arrivati."""
        if r.status_code == 206:
            m = re.fullmatch(r"bytes (\d+)-\d+/(\d+)", r.headers.get("content-range", "").strip())
            if not m or int(m[1]) != self.scaricati:
                raise NonScaricabile("intervallo diverso da quello chiesto")
            return int(m[2])
        if r.status_code != 200:
            raise Interrotto(f"HTTP {r.status_code}")
        self.intervalli = False
        if self.scaricati:
            raise NonScaricabile("la sorgente non permette di riprendere il download")
        if not r.headers.get("content-length", "").isdigit():
            raise NonScaricabile("dimensione sconosciuta")
        return int(r.headers["content-length"])

    def _controlla_limiti(self, totale: int, r: httpx.Response) -> None:
        tipo = r.headers.get("content-type", "").split(";")[0].strip().lower()
        if tipo.startswith("text/") or "mpegurl" in tipo or "dash" in tipo:  # pagina di errore o elenco di segmenti
            raise NonScaricabile(f"non è un file audio ({tipo})")
        if not totale:
            raise NonScaricabile("file vuoto")
        if totale > MUSICA_MAX_MB * 1_000_000:
            raise NonScaricabile(f"{totale / 1e6:.0f} MB, oltre MUSICA_MAX_MB")
        if shutil.disk_usage(CARTELLA).free < totale + SPAZIO_LIBERO_MINIMO:
            raise NonScaricabile("poco spazio libero sul disco")
        self.tipo = tipo or self.tipo

    # ------------------------------------------------------------ lettura

    async def leggi(self, da: int, a: int) -> AsyncIterator[bytes]:
        """Byte da 'da' ad 'a' compresi, aspettando quelli non ancora scaricati."""
        errori = 0
        try:
            f = open(self.percorso, "rb", buffering=0)
        except OSError as e:
            raise Interrotto("file locale cancellato") from e
        with f:
            while da <= a:
                if da < self.scaricati:
                    pezzo = await asyncio.to_thread(
                        os.pread, f.fileno(), min(PEZZO, self.scaricati - da, a - da + 1), da
                    )
                    if not pezzo:
                        raise Interrotto("file locale incompleto")
                    da += len(pezzo)
                    yield pezzo
                    continue
                lontano = self.stato == FALLITO or da > self.scaricati + MARGINE
                if self.intervalli and lontano and errori <= TENTATIVI:
                    try:
                        async with contextlib.aclosing(self._dalla_sorgente(da, min(a, da + BLOCCO - 1))) as pezzi:
                            async for pezzo in pezzi:
                                da += len(pezzo)
                                errori = 0
                                yield pezzo
                                if da < self.scaricati:  # il download è arrivato fin qui: si continua dal file
                                    break
                    except (httpx.HTTPError, Interrotto):
                        errori += 1
                        await asyncio.sleep(0.25 * 2**errori)
                elif self.stato == IN_CORSO:
                    await self._novita.wait()
                else:
                    raise Interrotto("download non completato")

    async def _dalla_sorgente(self, da: int, a: int) -> AsyncIterator[bytes]:
        async with (
            self._client() as http,
            http.stream("GET", self.url, headers=self._intestazioni(da, a)) as r,
        ):
            if r.status_code != 206 or not r.headers.get("content-range", "").startswith(f"bytes {da}-"):
                raise Interrotto(f"HTTP {r.status_code}")
            mancano = a - da + 1
            async for pezzo in r.aiter_raw(PEZZO):
                pezzo = pezzo[:mancano]
                mancano -= len(pezzo)
                if pezzo:
                    yield pezzo
            if mancano:
                raise Interrotto("la sorgente ha chiuso prima della fine")


class BraniLocali:
    """I brani sul disco, per id del video: di norma quello in riproduzione e il successivo."""

    def __init__(self) -> None:
        self.abilitato = MUSICA_DOWNLOAD
        self._brani: dict[str, Scaricamento] = {}
        self._sospeso_fino = 0.0
        self._prossimo_controllo = 0.0

    @property
    def attivo(self) -> bool:
        return self.abilitato and time.monotonic() >= self._sospeso_fino

    def __len__(self) -> int:
        return len(self._brani)

    def __contains__(self, chiave: str) -> bool:
        return chiave in self._brani

    def sospendi(self) -> None:
        """Il bridge non raggiunge questo server: per qualche ora si usano gli indirizzi originali."""
        self._sospeso_fino = time.monotonic() + SOSPENSIONE

    async def apri(self, chiave: str, info: dict) -> str | None:
        """Avvia il download (o riusa quello già fatto) e ritorna l'indirizzo per il bridge; None = usa l'originale."""
        if not self.attivo or not info.get("scaricabile"):
            return None
        base = await asyncio.to_thread(indirizzo_base)
        if not base:
            return None
        s = self._brani.get(chiave)
        if s is None or s.stato == FALLITO:
            self.scarta(chiave)
            s = self._brani[chiave] = Scaricamento(info["url"], info.get("headers") or {})
            s.avvia()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(s.pronto.wait(), ATTESA_AVVIO)
        if s.totale is None or s.stato == FALLITO:
            self.scarta(chiave)
            return None
        s.letture = 0
        return f"{base}{PREFISSO_MUSICA}{s.token}"

    def letture(self, chiave: str) -> int:
        s = self._brani.get(chiave)
        return s.letture if s else 0

    async def attendi(self, chiave: str) -> None:
        """Aspetta la fine del download di un brano (subito, se non è in corso)."""
        if (s := self._brani.get(chiave)) is not None:
            await s.finito.wait()

    def scarta(self, chiave: str) -> None:
        if (s := self._brani.pop(chiave, None)) is not None:
            s.elimina()

    def tieni(self, chiavi: Iterable[str]) -> None:
        """Cancella tutti i brani tranne quelli indicati, compresi i file rimasti da un avvio precedente."""
        chiavi = set(chiavi)
        for chiave in [c for c in self._brani if c not in chiavi]:
            self.scarta(chiave)
        self._cancella_file(0)

    def pulisci(self, *, avvio: bool = False) -> None:
        """Cancella i file troppo vecchi (es. un brano lasciato in pausa); all'avvio anche i download a metà."""
        if not avvio and time.monotonic() < self._prossimo_controllo:
            return
        self._prossimo_controllo = time.monotonic() + 600
        for chiave, s in list(self._brani.items()):
            with contextlib.suppress(OSError):
                if time.time() - s.percorso.stat().st_mtime > DURATA_FILE:
                    self.scarta(chiave)
        self._cancella_file(DURATA_FILE)

    def _cancella_file(self, eta: float) -> None:
        """File che non sono dei brani attuali: i completi solo se più vecchi di 'eta' secondi."""
        attuali = {s.token for s in self._brani.values()}
        for f in CARTELLA.glob("*.*") if CARTELLA.is_dir() else ():
            with contextlib.suppress(OSError):
                if f.stem not in attuali and (f.suffix == ".parte" or time.time() - f.stat().st_mtime >= eta):
                    f.unlink()

    def chiudi(self) -> None:
        for s in self._brani.values():
            if s.stato == IN_CORSO:
                s.elimina()

    def risposta(self, token: str, metodo: str, intervallo: str) -> Response:
        s = next((x for x in self._brani.values() if secrets.compare_digest(x.token, token)), None)
        if s is None:  # brano di prima di un riavvio: vale finché c'è il file
            percorso = CARTELLA / f"{token}.audio"
            if re.fullmatch(r"[\w-]{32}", token, re.ASCII) and percorso.is_file():
                return FileResponse(percorso, media_type="application/octet-stream")
            return PlainTextResponse("Brano non disponibile", status_code=404)
        if metodo == "GET":
            s.letture += 1
        if s.stato == COMPLETO:
            return FileResponse(s.percorso, media_type=s.tipo)
        if s.totale is None:
            return PlainTextResponse("Brano non ancora disponibile", status_code=503)
        m = re.fullmatch(r"bytes=(\d+)-(\d*)", intervallo.strip())
        da, a = (int(m[1]), min(int(m[2] or s.totale - 1), s.totale - 1)) if m else (0, s.totale - 1)
        if da > a:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{s.totale}"})
        intestazioni = {"Accept-Ranges": "bytes", "Content-Length": str(a - da + 1)}
        if m:
            intestazioni["Content-Range"] = f"bytes {da}-{a}/{s.totale}"
        stato = 206 if m else 200
        if metodo == "HEAD":
            return Response(status_code=stato, headers=intestazioni, media_type=s.tipo)
        return _Flusso(s.leggi(da, a), status_code=stato, headers=intestazioni, media_type=s.tipo)


class _Flusso(StreamingResponse):
    """Se i dati finiscono prima del previsto chiude la connessione: il bridge vede un errore, non la fine del brano."""

    async def stream_response(self, send) -> None:
        try:
            await super().stream_response(send)
        except Interrotto as e:
            logger.warning(f"[musica] invio del brano al bridge interrotto: {e}")

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        except asyncio.CancelledError:  # arresto del server a metà brano: la richiesta finisce qui, senza traccia
            logger.info("[musica] invio del brano al bridge interrotto dall'arresto del server")


def indirizzo_base() -> str:
    """http://IP:porta di questo server visto dal bridge ('' se non si riesce a ricavare)."""
    if MUSICA_URL_LOCALE:
        return MUSICA_URL_LOCALE
    bridge = urlparse(ECHO_BRIDGE_URL)
    try:
        # nessun dato inviato: la connessione UDP serve solo a sapere da quale indirizzo si raggiunge il bridge
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((bridge.hostname, bridge.port or 80))
            return f"http://{s.getsockname()[0]}:{MCP_PORT}"
    except (OSError, TypeError, ValueError) as e:
        logger.warning(f"[musica] indirizzo locale del server non ricavabile: {e}. Indicalo in MUSICA_URL_LOCALE")
        return ""


BRANI = BraniLocali()


@mcp.custom_route(PREFISSO_MUSICA + "{token}", methods=["GET", "HEAD"])
async def servi_brano(request):
    return BRANI.risposta(request.path_params["token"], request.method, request.headers.get("range", ""))
