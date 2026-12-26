"""Strumenti: musica da YouTube stile Alexa, riprodotta sugli Echo tramite il bridge vocale."""

import asyncio
import contextlib
import re
import threading
import time
from dataclasses import asdict, dataclass
from typing import Literal
from urllib.parse import parse_qs, urlparse

from mcp.server.fastmcp import Context

from nucleo import echo_bridge
from nucleo.avanzamento import avanza
from nucleo.brani_locali import BRANI
from nucleo.configurazione import DATA_DIR, env_bool, env_int, logger
from nucleo.esecutori import YOUTUBE, in_thread
from nucleo.eventi_echo import gestore, nome_echo
from nucleo.server import FUNZIONALITA, UserError, tool
from nucleo.utilita import JsonStore, fmt_durata, normalizza

try:
    import yt_dlp
except ImportError:  # pragma: no cover
    yt_dlp = None

try:
    from ytmusicapi import YTMusic
except ImportError:  # pragma: no cover
    YTMusic = None


MUSIC_START_TIMEOUT = env_int("MUSIC_START_TIMEOUT", 45)
# risultati delle ricerche riusati per qualche ora (la stessa richiesta parte subito); 0 = nessuna cache
MUSICA_CACHE_ORE = env_int("MUSICA_CACHE_ORE", 6)
# secondi entro i quali il bridge deve cominciare a leggere un brano scaricato su questo server
ATTESA_LETTURA = 8
MAX_TENTATIVI_BRANO = 3  # risultati provati se i primi non si possono riprodurre
# dopo un riavvio del server la musica riprende da sola solo se è stato breve; la coda resta comunque
RIPRESA_ENTRO = 10 * 60
SALVA_POSIZIONE_OGNI = 20  # secondi
# secondi prima di far ripartire una radio il cui flusso si è interrotto; finiti i tentativi si rinuncia
ATTESE_DIRETTA = (0, 5, 15, 30, 60)
# cache di yt-dlp (player di YouTube e soluzione della firma): senza, ogni brano li ricalcola
_CARTELLA_CACHE_YTDLP = DATA_DIR / "cache" / "yt-dlp"

# la musica suona solo sugli Echo: serve il bridge
FUNZIONALITA["music"] = env_bool("ENABLE_MUSIC", True) and yt_dlp is not None and echo_bridge.attivo()


_RE_ETICHETTE = re.compile(
    r"\s*[\(\[][^\)\]]*(official|ufficiale|video|audio|lyric|testo|remaster|hd|4k|visualizer)[^\)\]]*[\)\]]",
    re.I,
)


def rispondi(dettagli: str, frase: str, *, se: str = "") -> str:
    """Risultato per il modello: i dettagli e la frase breve da dire all'utente, così non ne improvvisa una lunga.

    'se' limita la frase a un caso (es. "se chiede cosa sta suonando"): per le altre domande valgono i dettagli."""
    if se:
        return f"{dettagli}\nRisposta per l'utente {se} (breve, senza aggiungere altro): {frase}"
    return f"{dettagli}\nRisposta per l'utente (dilla così, senza aggiungere altro): {frase}"


def nome_brano(b: "Brano") -> str:
    """Titolo da dire a voce: senza etichette come "(Official Video)", con l'artista se c'è."""
    titolo = titolo_pulito(b.titolo)
    return f"{titolo} di {b.artista}" if b.artista and normalizza(b.artista) not in normalizza(titolo) else titolo


class BranoNonRiproducibile(UserError):
    """YouTube non dà l'audio di questo brano: gli altri possono funzionare."""


def _motivo_youtube(e: Exception) -> str:
    """L'errore di yt-dlp (in inglese e lungo) in poche parole da dire all'utente."""
    testo = str(e).lower()
    for indizi, motivo in (
        (("confirm your age", "age-restricted"), "richiede la verifica dell'età"),
        (("in your country", "geo restrict", "not made this video available"), "non è disponibile in Italia"),
        (("private video",), "è un video privato"),
        (("not a bot", "too many requests", "429"), "YouTube al momento rifiuta le richieste di questo server"),
        (("unavailable", "removed", "terminated"), "non è più disponibile"),
        (("timed out", "timeout", "resolve", "connection", "network"), "YouTube non risponde"),
    ):
        if any(i in testo for i in indizi):
            return motivo
    return "YouTube non lo rende disponibile"


def titolo_pulito(titolo: str) -> str:
    """Titolo senza etichette come "(Official Video)"."""
    return _RE_ETICHETTE.sub("", titolo).strip(" -–|") or titolo


def _copertina(miniature: list | None) -> str:
    """URL della miniatura più grande; quelle di YouTube Music (es. ...=w60-h60-l90-rj) si chiedono a 544 px."""
    valide = [m for m in miniature or [] if isinstance(m, dict) and m.get("url")]
    if not valide:
        return ""
    url = max(valide, key=lambda m: m.get("width") or 0)["url"]
    return re.sub(r"=w\d+-h\d+", "=w544-h544", url) if "googleusercontent.com/" in url else url


def _album(item: dict) -> str:
    album = item.get("album")
    return (album.get("name") or "") if isinstance(album, dict) else ""


def _scadenza_audio(url: str) -> float:
    """Fino a quando riusare un URL audio: 15 minuti prima della scadenza indicata da YouTube (max 6 ore)."""
    adesso = time.time()
    try:
        scade = float(parse_qs(urlparse(url).query).get("expire", ["0"])[0])
    except (TypeError, ValueError):
        scade = 0
    return min(scade - 900, adesso + 6 * 3600) if scade else adesso + 3600


@dataclass
class Brano:
    video_id: str
    titolo: str
    artista: str = ""
    durata: str = ""
    album: str = ""
    copertina: str = ""

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.video_id}"

    def descr(self) -> str:
        return (
            f"«{self.titolo}»"
            + (f" di {self.artista}" if self.artista else "")
            + (f" ({self.durata})" if self.durata else "")
        )


_RE_YT_ID = re.compile(r"(?:v=|youtu\.be/|/shorts/|/embed/)([A-Za-z0-9_-]{11})")


class YouTube:
    def __init__(self) -> None:
        self._ytm = None
        self._lock = threading.Lock()

    def _ytmusic(self):
        if YTMusic is None:
            return None
        with self._lock:
            if self._ytm is None:
                try:
                    self._ytm = YTMusic(language="it", location="IT")
                except Exception as e:
                    logger.warning(f"YTMusic non inizializzabile: {e}")
                    return None
            return self._ytm

    @staticmethod
    def _ydl(extra: dict | None = None):
        opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "noplaylist": True,
            "socket_timeout": 15,
            "cachedir": str(_CARTELLA_CACHE_YTDLP),
            # per l'URL audio diretto non servono i manifest DASH e HLS: sono richieste in più
            "youtube_include_dash_manifest": False,
            "youtube_include_hls_manifest": False,
        }
        opts.update(extra or {})
        return yt_dlp.YoutubeDL(opts)

    def preriscalda(self) -> None:
        """Prepara YouTube Music all'avvio del server, così la prima richiesta non paga l'inizializzazione."""
        self._ytmusic()

    @staticmethod
    def _artisti(item: dict) -> str:
        arts = item.get("artists") or []
        return ", ".join(a.get("name", "") for a in arts if isinstance(a, dict) and a.get("name"))

    def cerca(self, query: str, n: int = 5) -> list[Brano]:
        m = _RE_YT_ID.search(query)
        if m:
            with self._ydl() as ydl:
                info = ydl.extract_info(m.group(1), download=False)
            return [
                Brano(
                    info["id"],
                    info.get("title", ""),
                    info.get("artist") or info.get("uploader", ""),
                    fmt_durata(info.get("duration") or 0),
                )
            ]
        ytm = self._ytmusic()
        if ytm is not None:
            for filtro in ("songs", "videos"):
                try:
                    res = [r for r in ytm.search(query, filter=filtro, limit=n) if r.get("videoId")]
                    if res:
                        return [
                            Brano(
                                r["videoId"],
                                r.get("title", ""),
                                self._artisti(r),
                                r.get("duration") or "",
                                _album(r),
                                _copertina(r.get("thumbnails")),
                            )
                            for r in res[:n]
                        ]
                except Exception as e:
                    logger.warning(f"Ricerca YouTube Music fallita ({filtro}): {e}")
        with self._ydl({"extract_flat": True}) as ydl:
            info = ydl.extract_info(f"ytsearch{n}:{query}", download=False)
        return [
            Brano(
                e["id"],
                e.get("title", ""),
                e.get("channel") or e.get("uploader") or "",
                fmt_durata(e.get("duration") or 0) if e.get("duration") else "",
            )
            for e in (info.get("entries") or [])
            if e.get("id")
        ]

    def simili(self, video_id: str, n: int = 30) -> list[Brano]:
        ytm = self._ytmusic()
        if ytm is not None:
            try:
                res = ytm.get_watch_playlist(videoId=video_id, radio=True, limit=n)
                brani = [
                    Brano(
                        t["videoId"],
                        t.get("title", ""),
                        self._artisti(t),
                        t.get("length") or "",
                        _album(t),
                        _copertina(t.get("thumbnail")),
                    )
                    for t in res.get("tracks", [])
                    if t.get("videoId")
                ]
                if brani:
                    return brani
            except Exception as e:
                logger.warning(f"Radio YouTube Music fallita: {e}")
        with self._ydl({"extract_flat": True, "noplaylist": False, "playlistend": n}) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}&list=RD{video_id}", download=False)
        return [
            Brano(e["id"], e.get("title", ""), e.get("channel") or e.get("uploader") or "")
            for e in (info.get("entries") or [])
            if e.get("id")
        ]

    def stream(self, video_id: str) -> dict:
        with self._ydl({"format": "bestaudio[ext=m4a]/bestaudio[acodec^=mp4a]/bestaudio/best"}) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
        return {
            "url": info["url"],
            "titolo": info.get("title", ""),
            "headers": info.get("http_headers") or {},
            "durata": info.get("duration") or 0,
            "album": info.get("album") or "",
            "copertina": info.get("thumbnail") or "",
            # un solo file: non i manifest né le dirette, che non hanno una fine
            "scaricabile": info.get("protocol") in ("http", "https") and not info.get("is_live"),
        }


class BackendEcho:
    """Riproduzione sull'Echo tramite il bridge (POST /api/music): il bridge decodifica l'URL con ffmpeg."""

    def __init__(self, echo: str, yt: YouTube) -> None:
        self.echo = echo  # vuoto = l'Echo dell'ultima richiesta vocale (fissato al primo play)
        self.yt = yt
        self._url_corrente = ""
        self.ultima_posizione = 0.0  # secondi: dove era arrivato il brano all'ultimo controllo

    @property
    def nome(self) -> str:
        return self.echo or "Echo"

    async def _musica(self, azione: str, **dati) -> dict:
        try:
            return await echo_bridge.richiesta("/api/music", {"action": azione, "echo": self.echo, **dati})
        except echo_bridge.BridgeError as e:
            raise UserError(str(e)) from e

    async def riproduci(self, brano: Brano, info: dict, locale: str | None = None, da: float = 0.0) -> None:
        """Manda al bridge l'audio del brano (info: da LettoreMusicale.audio) e ciò che gli Echo con schermo mostrano.

        locale: indirizzo su questo server, se il brano viene scaricato (vedi nucleo/brani_locali.py).
        da: secondo da cui partire.
        Un bridge che non conosce artist, album, duration e image li ignora."""
        self._url_corrente = locale or info["url"]
        self.ultima_posizione = da
        schermo = {
            "artist": brano.artista,
            "album": brano.album or info.get("album"),
            "duration": info.get("durata"),
            "image": brano.copertina or info.get("copertina"),
            "seek": round(da),
        }
        avanza(f"Avvio la riproduzione su {self.nome}")
        r = await self._musica(
            "play",
            url=self._url_corrente,
            headers={} if locale else info.get("headers") or {},
            title=titolo_pulito(brano.titolo),
            **{k: v for k, v in schermo.items() if v},
        )
        if not self.echo and r.get("echo"):
            self.echo = r["echo"]  # i comandi successivi vanno allo stesso Echo

    async def _stato(self) -> dict:
        return await self._musica("status")

    async def stato(self) -> str:
        """playing, paused, attesa, altro; a musica ferma: finito, errore, fermato (idle = non lo dice)."""
        s = await self._stato()
        st = s.get("state", "")
        if st == "idle" and "reason" in s:
            # "fermato" anche senza motivo: solo la fine del brano (o un brano guasto) fa partire il successivo
            return {"finished": "finito", "error": "errore"}.get(s["reason"], "fermato")
        if st == "playing" and s.get("url") and self._url_corrente and s["url"] != self._url_corrente:
            return "altro"
        if st != "idle" and isinstance(s.get("position"), int | float):
            self.ultima_posizione = float(s["position"])
        if st == "interrupted":  # in pausa per la voce o un annuncio: riprende da sola
            return "paused"
        return {"playing": "playing", "paused": "paused", "idle": "idle"}.get(st, "attesa")

    async def posizione(self) -> str:
        s = await self._stato()
        pos = s.get("position")
        testo = fmt_durata(pos) if pos else ""
        sl = s.get("sleep") or {}
        if sl.get("seconds_left"):
            testo += f"{' · ' if testo else ''}spegnimento tra {fmt_durata(sl['seconds_left'])}"
        return testo

    async def pausa(self) -> None:
        await self._musica("pause")

    async def riprendi(self) -> None:
        await self._musica("resume")

    async def stop(self) -> None:
        await self._musica("stop")

    async def volume(self) -> int | None:
        """Volume 0-100, None se l'Echo non l'ha comunicato."""
        try:
            nome, v = await echo_bridge.volume(self.echo)
        except echo_bridge.BridgeError as e:
            raise UserError(str(e)) from e
        self.echo = self.echo or nome  # la modifica che segue deve andare all'Echo appena letto
        return v

    async def imposta_volume(self, v: int) -> None:
        try:
            await echo_bridge.imposta_volume(v, self.echo)
        except echo_bridge.BridgeError as e:
            raise UserError(f"{e}. Usa i tasti del volume dell'Echo.") from e

    async def spegni_tra(self, minuti: float) -> None:
        await self._musica("sleep", minutes=minuti, fade=30)

    async def chiudi(self) -> None:
        pass


class LettoreMusicale:
    def __init__(self) -> None:
        self.yt = YouTube()
        self.coda: list[Brano] = []
        self.indice = -1
        self.backend: BackendEcho | None = None
        self.attivo = False
        self.radio = True
        self._lock = asyncio.Lock()
        self._monitor: asyncio.Task | None = None
        self._avvio = 0.0
        self._visto_play = False
        self._fallimenti = 0  # brani falliti di fila
        self._ritentato = False  # il brano in corso è già stato fatto ripartire dopo un errore
        self._estendendo = False
        self._ids: set[str] = set()
        self._cache_ricerche: dict[tuple[str, int], tuple[float, list[Brano]]] = {}
        self._cache_audio: dict[str, tuple[float, dict]] = {}
        self._preparazione: asyncio.Task | None = None
        self._in_preparazione = ""  # id del brano
        self._locale = False  # il brano in corso è servito da questo server
        self._preriscaldo: asyncio.Task | None = None
        self._compiti: set[asyncio.Task] = set()  # lavori in sottofondo: senza un riferimento Python può fermarli
        self._fermate = 0  # quante volte l'utente ha fermato la musica: annulla un avvio ancora in preparazione
        self._durata = 0.0  # secondi del brano in corso
        self._ripresa = False  # brano avviato prima di un riavvio del server
        self.diretta: dict | None = None  # radio avviata dallo strumento 'radio' (vedi avvia_diretta)
        self.archivio = JsonStore(DATA_DIR / "musica.json", {})
        self._salvato: tuple = ()
        self._salvato_alle = 0.0
        self._ultimo_errore = ""

    def _in_sottofondo(self, coro) -> None:
        compito = asyncio.get_running_loop().create_task(coro)
        self._compiti.add(compito)
        compito.add_done_callback(self._compiti.discard)

    def ferma(self) -> None:
        """L'utente ha fermato la musica: non parte più nulla, nemmeno quello che si stava preparando."""
        self.attivo = False
        self.diretta = None
        self._fermate += 1

    async def trova(self, richiesta: str, n: int) -> list[Brano]:
        """Brani per la richiesta: dalla cache se la stessa richiesta è stata fatta da poco."""
        chiave = (normalizza(richiesta), n)
        voce = self._cache_ricerche.get(chiave)
        if voce and voce[0] > time.time():
            return voce[1]
        try:
            brani = await in_thread(YOUTUBE, self.yt.cerca, richiesta, n)
        except Exception as e:
            logger.warning(f"[musica] ricerca non riuscita: {e}")
            raise UserError(f"Ricerca su YouTube non riuscita: {_motivo_youtube(e)}.") from e
        if brani and MUSICA_CACHE_ORE > 0:
            if len(self._cache_ricerche) >= 200:
                self._cache_ricerche.pop(next(iter(self._cache_ricerche)))
            self._cache_ricerche[chiave] = (time.time() + MUSICA_CACHE_ORE * 3600, brani)
        return brani

    async def audio(self, brano: Brano) -> tuple[dict, bool]:
        """(url e intestazioni dell'audio, True se dalla cache). Gli URL scadono: si riusano fino a poco prima."""
        voce = self._cache_audio.get(brano.video_id)
        if voce and voce[0] > time.time():
            return voce[1], True
        try:
            info = await in_thread(YOUTUBE, self.yt.stream, brano.video_id)
        except Exception as e:
            logger.warning(f"[musica] audio di {brano.descr()} non disponibile: {e}")
            raise BranoNonRiproducibile(f"Non posso riprodurre {nome_brano(brano)}: {_motivo_youtube(e)}.") from e
        if len(self._cache_audio) >= 100:
            self._cache_audio.pop(next(iter(self._cache_audio)))
        self._cache_audio[brano.video_id] = (_scadenza_audio(info.get("url", "")), info)
        return info, False

    async def _apri_locale(self, brano: Brano, info: dict) -> str | None:
        """Indirizzo del brano su questo server, None se il bridge deve leggerlo da YouTube."""

        async def rinnova() -> dict:
            self._cache_audio.pop(brano.video_id, None)
            return (await self.audio(brano))[0]

        return await BRANI.apri(brano.video_id, info, rinnova)

    @property
    def _prossimo(self) -> Brano | None:
        return self.coda[self.indice + 1] if 0 <= self.indice + 1 < len(self.coda) else None

    def _prepara_prossimo(self) -> None:
        """Ricava in anticipo l'audio del brano successivo e lo scarica appena quello in corso è completo."""
        attuale, prossimo = self.corrente, self._prossimo
        if attuale is None or prossimo is None:
            return
        if self._preparazione is not None and not self._preparazione.done():
            if self._in_preparazione == prossimo.video_id:
                return
            self._preparazione.cancel()  # la coda è cambiata
        voce = self._cache_audio.get(prossimo.video_id)
        if voce and voce[0] > time.time() and (not BRANI.attivo or prossimo.video_id in BRANI):
            return

        async def prepara() -> None:
            try:
                info, _ = await self.audio(prossimo)
                if BRANI.attivo:
                    await BRANI.attendi(attuale.video_id)
                    if self.attivo:
                        self._cancella_altri()
                        await self._apri_locale(prossimo, info)
            except Exception as e:
                logger.info(f"[musica] brano successivo non preparato: {e}")

        self._in_preparazione = prossimo.video_id
        self._preparazione = asyncio.get_running_loop().create_task(prepara())

    def _cancella_altri(self) -> None:
        """Sul disco restano solo il brano in corso e il successivo."""
        BRANI.tieni(b.video_id for b in (self.corrente, self._prossimo) if b is not None)

    @property
    def corrente(self) -> Brano | None:
        return self.coda[self.indice] if 0 <= self.indice < len(self.coda) else None

    def avvia_monitor(self) -> None:
        if self._monitor is None or self._monitor.done():
            self._monitor = asyncio.get_running_loop().create_task(self._ciclo_monitor())

    def preriscalda(self) -> None:
        """All'avvio del server prepara YouTube Music in sottofondo: la prima richiesta non aspetta."""
        prepara = getattr(self.yt, "preriscalda", None)
        if prepara is not None:
            self._preriscaldo = asyncio.get_running_loop().create_task(in_thread(YOUTUBE, prepara))

    async def chiudi(self) -> None:
        if self._monitor:
            self._monitor.cancel()
        self._salva(subito=True)
        BRANI.chiudi()

    # ------------------------------------------------------------ riavvii del server

    def _salva(self, *, subito: bool = False) -> None:
        """Salva coda e brano in corso, se sono cambiati; la posizione nel brano solo ogni tanto."""
        b = self.backend
        stato = (
            self.attivo,
            self.indice,
            self.radio,
            b.echo if b else "",
            b._url_corrente if b else "",
            tuple(x.video_id for x in self.coda),
            (self.diretta or {}).get("dati", {}).get("url"),
        )
        adesso = time.time()
        if stato == self._salvato and not (
            self.attivo and (subito or adesso - self._salvato_alle >= SALVA_POSIZIONE_OGNI)
        ):
            return
        if not self._salvato and not self.coda and self.diretta is None:
            return  # niente da ricordare: non si tocca quello che c'è
        self._salvato, self._salvato_alle = stato, adesso
        diretta = self.diretta and {k: self.diretta[k] for k in ("echo", "dati")}
        try:
            self.archivio.save(
                {
                    "salvato": adesso,
                    "attivo": self.attivo,
                    "echo": stato[3],
                    "url": stato[4],
                    "posizione": b.ultima_posizione if b else 0,
                    "durata": self._durata,
                    "indice": self.indice,
                    "radio": self.radio,
                    "coda": [asdict(x) for x in self.coda],
                    "diretta": diretta,
                }
            )
        except OSError as e:
            logger.warning(f"[musica] coda non salvata: {e}")

    async def _ripristina(self) -> None:
        """Dopo un riavvio del server ritrova la coda e, se è stato breve, continua la musica che suonava."""
        async with self._lock:
            if self.backend is not None or self.coda or self.diretta is not None:
                return
            try:
                dati = self.archivio.load()
                if not dati:
                    return
                coda = [Brano(**x) for x in dati["coda"]]
                indice, recente = int(dati["indice"]), time.time() - float(dati["salvato"]) < RIPRESA_ENTRO
                posizione, durata = float(dati["posizione"]), float(dati["durata"] or 0)
                if dati.get("diretta") and recente:
                    self.avvia_diretta(dati["diretta"]["echo"], dati["diretta"]["dati"])
            except (OSError, KeyError, TypeError, ValueError) as e:
                logger.warning(f"[musica] coda salvata non leggibile: {e!r}")
                return
            if not 0 <= indice < len(coda):
                return
            self.coda, self.indice, self.radio = coda, indice, bool(dati.get("radio", True))
            self._ids = {b.video_id for b in coda}
            self._durata = durata
            self.backend = BackendEcho(dati.get("echo") or "", self.yt)
            self.backend._url_corrente, self.backend.ultima_posizione = dati.get("url") or "", posizione
            if dati.get("attivo") and recente and self.diretta is None:
                # il brano servito da questo server si interrompe con il riavvio: il monitor lo fa ripartire da dov'era
                self.attivo = self._visto_play = self._ripresa = True
                self._avvio = time.monotonic()
                logger.info(f"[musica] ritrovata la coda dopo il riavvio: {self.corrente.descr()}")

    # ------------------------------------------------------------ radio e altra musica che non è la coda

    def avvia_diretta(self, echo: str, dati: dict) -> None:
        """Ricorda la radio avviata sull'Echo, per farla ripartire se il flusso si interrompe."""
        self.attivo = False
        self._fermate += 1
        self.diretta = {"echo": echo, "dati": dati, "tentativi": 0, "avvio": time.monotonic(), "caduta": 0.0}

    async def _controlla_diretta(self) -> None:
        d = self.diretta
        s = await BackendEcho(d["echo"], self.yt)._stato()
        if self.diretta is not d:
            return
        adesso = time.monotonic()
        if s.get("state") != "idle":
            if s.get("url") and s["url"] != d["dati"]["url"]:
                self.diretta = None  # sta suonando altro
            elif adesso - d["avvio"] > 60:
                d["tentativi"] = 0
            return
        if s.get("reason") not in ("error", "finished"):  # fermata dall'utente o dallo spegnimento programmato
            self.diretta = None
            return
        if d["tentativi"] >= len(ATTESE_DIRETTA):
            logger.warning(f"[radio] {d['dati'].get('title')}: il flusso non riparte, rinuncio")
            self.diretta = None
            return
        d["caduta"] = d["caduta"] or adesso
        if adesso - d["caduta"] < ATTESE_DIRETTA[d["tentativi"]]:
            return
        d["tentativi"] += 1
        d["avvio"], d["caduta"] = adesso, 0.0
        logger.info(f"[radio] flusso interrotto, riprovo ({d['tentativi']}/{len(ATTESE_DIRETTA)})")
        await BackendEcho(d["echo"], self.yt)._musica("play", **d["dati"])

    async def fuori_coda(self) -> tuple[BackendEcho, dict] | None:
        """(Echo, stato) di ciò che suona senza essere la coda in corso: una radio, o musica avviata da altri."""
        if self.attivo and self.backend is not None:
            return None
        backend = BackendEcho((self.diretta or {}).get("echo") or echo_bridge.echo_predefinito(), self.yt)
        s = await backend._stato()
        if s.get("state") not in ("playing", "paused", "interrupted"):
            return None
        if self.backend is not None and s.get("url") and s["url"] == self.backend._url_corrente:
            return None
        backend.echo = backend.echo or s.get("echo") or ""
        return backend, s

    async def risolvi_echo(self, echo: str) -> BackendEcho:
        """Backend per l'Echo indicato ('' o 'echo' = quello che ha ricevuto l'ultima richiesta vocale)."""
        e = (echo or "").strip()
        n = normalizza(e)
        if not n or n in echo_bridge.PAROLE_ECHO:
            nome = echo_bridge.echo_predefinito()
        else:
            ricerca = n
            for parola in echo_bridge.PAROLE_ECHO:  # "alexa della cucina" -> "cucina"
                if ricerca.startswith(parola + " "):
                    ricerca = ricerca[len(parola) :].strip().removeprefix("della ").removeprefix("del ").strip()
                    break
            try:
                nome = await echo_bridge.trova_echo(n) or await echo_bridge.trova_echo(ricerca)
                if nome is None:
                    disponibili = ", ".join(x.get("name", "") for x in await echo_bridge.elenco_echo())
                    raise UserError(f"Nessun Echo corrisponde a '{e}'. Disponibili: {disponibili or 'nessuno'}")
            except echo_bridge.BridgeError as err:
                raise UserError(str(err)) from err
        if isinstance(self.backend, BackendEcho) and nome and self.backend.echo == nome:
            return self.backend
        return BackendEcho(nome, self.yt)

    async def spegni_tra(self, minuti: float, backend: BackendEcho) -> str:
        await backend.spegni_tra(minuti)  # il bridge abbassa piano il volume prima di fermarsi
        if minuti <= 0:
            return rispondi("Spegnimento programmato annullato.", "Ok, niente spegnimento.")
        quando = fmt_durata(minuti * 60)
        return rispondi(f"La musica si fermerà tra {quando}.", f"Spengo la musica tra {quando}.")

    async def _avvia_corrente(
        self, inizio: float | None = None, ricerca: float = 0.0, *, automatico: bool = False, riprova: bool = False
    ) -> None:
        """automatico: lo decide il server, non l'utente: se intanto l'utente ferma la musica, non parte nulla.
        riprova: stesso brano dopo un errore, dal punto in cui era arrivato."""
        brano = self.corrente
        t0 = time.monotonic()
        fermate = self._fermate
        if not riprova:
            self.backend.ultima_posizione = 0.0
        da = self.backend.ultima_posizione
        self._ritentato = riprova
        # del brano precedente non deve restare nulla, anche se l'audio di questo non si trova
        self._locale = self._visto_play = False
        self._avvio = t0
        avanza("Preparo lo streaming del brano")
        info, da_cache = await self.audio(brano)
        locale = await self._apri_locale(brano, info)
        if (automatico and not self.attivo) or self._fermate != fermate:
            logger.info("[musica] fermata mentre si preparava il brano: non parte")
            self.attivo = False
            return
        self._locale = locale is not None
        self._durata = float(info.get("durata") or 0)
        self._ripresa = False
        self.diretta = None
        t1 = time.monotonic()
        self.attivo = True
        self._avvio = time.monotonic()
        self._visto_play = False
        logger.info(f"[musica] riproduco {brano.descr()} su {self.backend.nome}")
        await self.backend.riproduci(brano, info, locale, da)
        t2 = time.monotonic()
        logger.info(
            f"[musica] tempi: {f'ricerca {ricerca:.1f}s, ' if inizio is not None else ''}"
            f"indirizzo audio {t1 - t0:.1f}s{' (cache)' if da_cache else ''}, avvio sul bridge {t2 - t1:.1f}s"
            f", {BRANI.modo(brano.video_id)}" + (f", totale {t2 - inizio:.1f}s" if inizio is not None else "")
        )
        self._cancella_altri()
        self._prepara_prossimo()

    async def _estendi_coda(self) -> None:
        if self._estendendo or not self.coda:
            return
        self._estendendo = True
        try:
            seme = self.coda[-1]
            nuovi = await in_thread(YOUTUBE, self.yt.simili, seme.video_id, 30)
            aggiunti = 0
            titoli = {normalizza(b.titolo) for b in self.coda}
            for b in nuovi:
                if b.video_id in self._ids or normalizza(b.titolo) in titoli:
                    continue
                self.coda.append(b)
                self._ids.add(b.video_id)
                titoli.add(normalizza(b.titolo))
                aggiunti += 1
                if aggiunti >= 20:
                    break
            logger.info(f"[musica] aggiunti {aggiunti} brani simili a {seme.descr()}")
            self._prepara_prossimo()
        except Exception as e:
            logger.warning(f"[musica] impossibile trovare brani simili: {e}")
        finally:
            self._estendendo = False

    async def _primo_riproducibile(self, brani: list[Brano]) -> Brano:
        """Il primo dei risultati di cui YouTube dà l'audio (che resta in cache per l'avvio)."""
        errore = None
        for b in brani[:MAX_TENTATIVI_BRANO]:
            try:
                await self.audio(b)
                return b
            except BranoNonRiproducibile as e:
                errore = errore or e
                avanza("Il primo risultato non è disponibile, provo un'altra versione")
        raise errore

    def _istantanea(self) -> tuple[dict, str, float]:
        nomi = ("backend", "coda", "indice", "radio", "attivo", "diretta", "_ids", "_fallimenti", "_ritentato")
        nomi += ("_locale", "_visto_play", "_avvio", "_durata", "_ripresa")
        b = self.backend
        return {n: getattr(self, n) for n in nomi}, b._url_corrente if b else "", b.ultima_posizione if b else 0.0

    def _rimetti(self, istantanea: tuple[dict, str, float]) -> None:
        campi, url, posizione = istantanea
        for nome, valore in campi.items():
            setattr(self, nome, valore)
        if self.backend is not None:
            self.backend._url_corrente, self.backend.ultima_posizione = url, posizione

    async def riproduci(self, richiesta: str, echo: str, simili: bool) -> str:
        inizio, fermate = time.monotonic(), self._fermate
        avanza("Cerco il brano su YouTube")
        # la ricerca del brano e quella dell'Echo sul bridge sono indipendenti: insieme
        brani, nuovo_backend = await asyncio.gather(self.trova(richiesta, 5), self.risolvi_echo(echo))
        ricerca = time.monotonic() - inizio
        if not brani:
            raise UserError(f"Nessun brano trovato su YouTube per '{richiesta}'.")
        # fin qui, e finché l'audio non c'è, la musica in corso continua: se la richiesta fallisce non cambia nulla
        brano = await self._primo_riproducibile(brani)
        async with self._lock:
            if self._fermate != fermate:
                return rispondi("Avvio annullato: nel frattempo la musica è stata fermata.", "Ok, niente musica.")
            prima = self._istantanea()
            try:
                if self.backend is not None and self.backend is not nuovo_backend and self.attivo:
                    with contextlib.suppress(Exception):
                        await self.backend.stop()
                self.backend = nuovo_backend
                self.coda, self.indice, self.radio = [brano], 0, simili
                self._ids = {brano.video_id}
                self._fallimenti = 0
                await self._avvia_corrente(inizio, ricerca)
            except BaseException:  # anche una richiesta annullata a metà
                self._rimetti(prima)
                raise
            if self._fermate != fermate:
                return rispondi("Avvio annullato: nel frattempo la musica è stata fermata.", "Ok, niente musica.")
        self.avvia_monitor()
        if simili:
            self._in_sottofondo(self._estendi_coda())
        altri = [b for b in brani if b is not brano]
        dettagli = (
            f"In riproduzione: {brano.descr()} su {self.backend.nome}.\n"
            + ("" if brano is brani[0] else f"(Il primo risultato, {brani[0].descr()}, non è riproducibile.)\n")
            + (
                "Al termine continuerò con brani simili (radio)."
                if simili
                else "Riproduzione del solo brano richiesto."
            )
            + "\nAlternative trovate: "
            + "; ".join(b.descr() for b in altri[:3])
        )
        return rispondi(dettagli, f"Ecco {nome_brano(brano)}.")

    async def accoda(self, richiesta: str) -> str:
        brani = await self.trova(richiesta, 3)
        if not brani:
            raise UserError(f"Nessun brano trovato per '{richiesta}'.")
        b = brani[0]
        async with self._lock:
            if not self.attivo or self.corrente is None:
                pass
            else:
                self.coda.insert(self.indice + 1, b)
                self._ids.add(b.video_id)
                self._prepara_prossimo()
                return rispondi(f"Aggiunto come prossimo brano: {b.descr()}", f"Dopo questo metto {nome_brano(b)}.")
        return await self.riproduci(richiesta, "", self.radio)

    async def successivo(self, automatico: bool = False) -> str:
        if not self.coda:
            raise UserError("Nessuna riproduzione in corso.")
        if self.indice + 1 >= len(self.coda) and self.radio:
            await self._estendi_coda()
        if self.indice + 1 >= len(self.coda):
            self.attivo = False
            if not automatico:  # a brano finito sull'Echo non c'è niente da fermare
                with contextlib.suppress(Exception):
                    await self.backend.stop()
            return rispondi("Coda terminata: non ci sono altri brani.", "Non ci sono altri brani.")
        for tentativo in range(MAX_TENTATIVI_BRANO):
            self.indice += 1
            try:
                await self._avvia_corrente(automatico=automatico)
                break
            except BranoNonRiproducibile:
                # dal monitor i brani guasti li conta _brano_fallito; a richiesta si prova subito quello dopo
                if automatico or tentativo + 1 == MAX_TENTATIVI_BRANO or self._prossimo is None:
                    raise
        if not self.attivo:  # l'utente l'ha fermata nel frattempo
            return "Riproduzione fermata."
        if self.radio and len(self.coda) - self.indice <= 3:
            self._in_sottofondo(self._estendi_coda())
        return rispondi(
            f"Ora in riproduzione: {self.corrente.descr()}", f"Passo al prossimo brano: {nome_brano(self.corrente)}."
        )

    async def precedente(self) -> str:
        if self.indice <= 0:
            raise UserError("Non c'è un brano precedente.")
        self.indice -= 1
        try:
            await self._avvia_corrente()
        except BranoNonRiproducibile:
            self.indice += 1
            raise
        return rispondi(
            f"Ora in riproduzione: {self.corrente.descr()}", f"Torno al brano precedente: {nome_brano(self.corrente)}."
        )

    async def _ciclo_monitor(self) -> None:
        with contextlib.suppress(Exception):
            await self._ripristina()
        while True:
            try:
                await asyncio.sleep(2)
                if self.attivo and self.backend is not None:
                    async with self._lock:  # mai mentre parte un altro brano: lo stato sarebbe del precedente
                        if self.attivo:
                            await self._controlla_avanzamento()
                elif self.diretta is not None:
                    async with self._lock:
                        if self.diretta is not None:
                            await self._controlla_diretta()
                self._ultimo_errore = ""
                self._salva()
                BRANI.pulisci()
                if not self.attivo and len(BRANI):  # musica finita o fermata: i file non servono più
                    async with self._lock:
                        if not self.attivo:
                            BRANI.tieni(())
            except asyncio.CancelledError:
                return
            except Exception as e:
                if str(e) != self._ultimo_errore:  # con il bridge spento sarebbe lo stesso avviso ogni pochi secondi
                    logger.warning(f"[musica] errore nel monitor: {e}")
                    self._ultimo_errore = str(e)
                await asyncio.sleep(5)

    async def evento(self, echo: str) -> None:
        """Il bridge dice che un brano è finito o non si apre: subito il controllo che il monitor farebbe tra poco.

        Decide lo stato del bridge, non l'evento: se è doppio o in ritardo, o se suona già altro, non succede nulla.
        Il lock è quello del monitor e dei comandi: la coda (una sola, su un Echo alla volta) avanza una volta."""
        async with self._lock:
            if not self.attivo or self.backend is None:
                return
            if self.backend.echo and normalizza(self.backend.echo) != normalizza(echo):
                logger.info(f"[musica] evento di {echo} ignorato: la coda suona su {self.backend.nome}")
                return
            await self._controlla_avanzamento()

    async def _controlla_avanzamento(self) -> None:
        """Passa al brano successivo se quello in corso è finito; se non si apre lo riprova una volta, poi lo salta.

        Se la musica è stata fermata chiude la coda."""
        st = await self.backend.stato()
        trascorso = time.monotonic() - self._avvio
        if (
            self._locale
            and self.corrente is not None
            and not BRANI.letture(self.corrente.video_id)
            and ((st == "errore" and not self._ritentato) or (st in ("playing", "idle") and trascorso > ATTESA_LETTURA))
        ):
            logger.warning(
                "[musica] il bridge non legge i brani da questo server (firewall? vedi MUSICA_URL_LOCALE): "
                "uso l'indirizzo di YouTube"
            )
            BRANI.sospendi()
            await self._avvia_corrente(automatico=True, riprova=st == "errore")
            return
        if st == "playing":
            self._visto_play = True
            if trascorso > 15:  # il bridge dice "playing" anche mentre apre una sorgente che poi non va
                self._fallimenti = 0
            return
        if st in ("altro", "fermato"):  # fermato: spegnimento programmato o stop, la musica non deve ripartire da sola
            perche = "l'Echo sta riproducendo altro" if st == "altro" else "riproduzione fermata sull'Echo"
            logger.info(f"[musica] {perche}: interrompo la coda")
            self.attivo = False
            return
        if st not in ("idle", "finito", "errore"):
            return
        if st == "finito" and self._ripresa and self._durata - self.backend.ultima_posizione > 20:
            logger.info("[musica] brano interrotto dal riavvio del server: riparte da dov'era")
            await self._avvia_corrente(automatico=True, riprova=True)
            return
        if st == "errore" or (st == "idle" and not self._visto_play):
            if st == "idle" and trascorso < MUSIC_START_TIMEOUT:
                return
            if self.corrente is not None:  # l'audio ricavato non si apre (es. scaduto): non riusarlo
                self._cache_audio.pop(self.corrente.video_id, None)
                BRANI.scarta(self.corrente.video_id)
                if st == "errore" and not self._ritentato:
                    logger.warning("[musica] il brano si è interrotto o non si apre: riprovo con un indirizzo nuovo")
                    await self._avvia_corrente(automatico=True, riprova=True)
                    return
            if self._brano_fallito():
                return
        try:
            msg = await self.successivo(automatico=True)
        except Exception:
            # audio non trovato: al prossimo controllo si prosegue da qui. Con lo stato "errore" conta quel controllo
            if st == "finito":
                self._brano_fallito()
            raise
        logger.info(f"[musica] {msg}")

    def _brano_fallito(self) -> bool:
        """Conta un brano fallito: dopo 3 di fila la coda si chiude (True)."""
        self._fallimenti += 1
        logger.warning(f"[musica] il brano non è riproducibile ({self._fallimenti}/3)")
        if self._fallimenti >= 3:
            self.attivo = False
        return not self.attivo


LETTORE = LettoreMusicale()


@gestore(("music", "finished"), ("music", "error"))
async def _brano_terminato(evento: dict) -> None:
    await LETTORE.evento(nome_echo(evento))


@gestore(("music", "paused"))
async def _musica_in_pausa(evento: dict) -> None:
    """In pausa, dall'Echo o da un comando: non parte niente e la coda resta com'è."""
    logger.debug(f"[musica] in pausa su {nome_echo(evento)}")


@tool(
    "musica_riproduci",
    title="Riproduci musica",
    description=(
        "Riproduce musica da YouTube come un assistente vocale: cerca il brano/artista/genere richiesto "
        "(es. 'Bohemian Rhapsody Queen', 'musica jazz rilassante', 'ultimo singolo di Elodie' o un link YouTube) "
        "e la suona sull'Echo; finito il brano, continua automaticamente con brani simili. 'echo': su quale Echo "
        "(nome, es. 'cucina'); vuoto = quello che ha ricevuto la richiesta. "
        "simili=false per riprodurre solo il brano richiesto."
    ),
    group="music",
    annunci=[
        "Avvio la musica…",
        "Metto la musica…",
        "Preparo il brano…",
        "Faccio partire la musica…",
        "Avvio il brano…",
    ],
    avanzamento="Preparo la musica…",
)
async def musica_riproduci(richiesta: str, echo: str = "", simili: bool = True, ctx: Context | None = None) -> str:
    if not richiesta.strip():
        raise UserError("Indica cosa riprodurre.")
    return await LETTORE.riproduci(richiesta.strip(), echo, simili)


@tool(
    "musica_controlla",
    title="Controlla musica",
    description=(
        "Controlla la riproduzione musicale. azione: 'stato' (brano in corso, Echo, volume e prossimi brani: "
        "per 'che canzone è questa?'), 'accoda' (richiesta = brano da suonare subito dopo quello attuale, es. "
        "'dopo metti Volare'; se non c'è musica lo avvia), 'pausa', 'riprendi', 'stop', 'successivo' (salta), "
        "'precedente', 'volume' (valore da 0 a 10 come sull'Echo; oltre 10 è una percentuale), 'alza_volume' / "
        "'abbassa_volume' (valore = di quanti livelli su 10, default 1), "
        "'radio_on' / 'radio_off' (continua o no con brani simili), 'spegni_tra' (valore = minuti, 0 annulla: "
        "ferma la musica dopo quel tempo, es. 'spegni la musica tra mezz'ora')."
    ),
    group="music",
    annunci=[
        "Modifico la riproduzione…",
        "Controllo la musica…",
        "Agisco sulla riproduzione…",
        "Invio il comando…",
        "Eseguo il comando…",
    ],
)
async def musica_controlla(
    azione: Literal[
        "stato",
        "accoda",
        "pausa",
        "riprendi",
        "stop",
        "successivo",
        "precedente",
        "volume",
        "alza_volume",
        "abbassa_volume",
        "radio_on",
        "radio_off",
        "spegni_tra",
    ] = "stato",
    valore: int | None = None,
    richiesta: str = "",
) -> str:
    L = LETTORE
    if azione == "stato":
        return await _stato()
    if azione == "accoda":
        if not richiesta.strip():
            raise UserError("Indica il brano da mettere in coda (richiesta).")
        return await L.accoda(richiesta.strip())
    if azione in ("volume", "alza_volume", "abbassa_volume"):
        return await _volume(azione, valore)
    fuori = None
    if azione in ("pausa", "riprendi", "stop", "spegni_tra") or L.backend is None:
        if azione == "stop":  # anche se il brano si sta ancora preparando
            L._fermate += 1
        fuori = await L.fuori_coda()
        if fuori is None and L.backend is None:
            raise UserError("Nessuna riproduzione avviata.")
    if fuori is not None:  # una radio, o musica partita prima di un riavvio del server
        return await _controlla_fuori_coda(azione, valore, *fuori)
    if azione == "pausa":
        await L.backend.pausa()
        return rispondi("In pausa.", "Musica in pausa.")
    if azione == "riprendi":
        if not L.attivo and L.corrente:
            async with L._lock:
                await L._avvia_corrente()
            return rispondi(f"Riprendo: {L.corrente.descr()}", "Riprendo la musica.")
        await L.backend.riprendi()
        L.attivo = True
        return rispondi("Riprendo la riproduzione.", "Riprendo la musica.")
    if azione == "stop":
        L.ferma()
        await L.backend.stop()
        return rispondi("Riproduzione interrotta.", "Musica fermata.")
    if azione == "successivo":
        async with L._lock:
            return await L.successivo()
    if azione == "precedente":
        async with L._lock:
            return await L.precedente()
    if azione == "spegni_tra":
        return await L.spegni_tra(_minuti(valore), L.backend)
    if azione in ("radio_on", "radio_off"):
        L.radio = azione == "radio_on"
        if L.radio:
            L._in_sottofondo(L._estendi_coda())
        return rispondi(
            "Riproduzione continua di brani simili " + ("attivata." if L.radio else "disattivata."),
            "Finito questo brano continuo con brani simili." if L.radio else "Finito questo brano mi fermo.",
        )


def _minuti(valore: int | None) -> int:
    if valore is None:
        raise UserError("Indica tra quanti minuti fermare la musica (valore).")
    return max(0, int(valore))


async def _controlla_fuori_coda(azione: str, valore: int | None, backend: BackendEcho, stato: dict) -> str:
    """Comandi quando sull'Echo suona qualcosa che non è la coda di questo server."""
    titolo = stato.get("title") or "la musica"
    if azione == "pausa":
        await backend.pausa()
        return rispondi(f"In pausa: {titolo}.", "Musica in pausa.")
    if azione == "riprendi":
        await backend.riprendi()
        return rispondi(f"Riprendo: {titolo}.", "Riprendo la musica.")
    if azione == "stop":
        LETTORE.ferma()
        await backend.stop()
        return rispondi("Riproduzione interrotta.", "Musica fermata.")
    if azione == "spegni_tra":
        return await LETTORE.spegni_tra(_minuti(valore), backend)
    raise UserError(f"Sull'Echo c'è {titolo}, che non ha una coda di brani: chiedi una canzone per avviarne una.")


async def _volume(azione: str, valore: int | None) -> str:
    """Il volume è dell'Echo, non della musica: si legge e si cambia anche se non sta suonando niente."""
    L = LETTORE
    if L.backend is not None and L.attivo:
        backend = L.backend
    else:
        backend = BackendEcho((L.diretta or {}).get("echo") or echo_bridge.echo_predefinito(), L.yt)
    attuale = await backend.volume()
    if azione == "volume" and valore is not None:
        nuovo = percentuale_volume(valore)
    elif attuale is None:
        raise UserError("L'Echo non ha comunicato il volume attuale: indica il livello da impostare (da 0 a 10).")
    elif azione == "volume":
        livello = livello_volume(attuale)
        return rispondi(f"Volume attuale: {livello} su 10 ({attuale}%)", f"Il volume è a {livello}.")
    else:
        # da 10 in su è una percentuale: un aumento di 10 livelli su 10 porterebbe sempre al massimo
        passo = abs(int(valore)) if valore else 10
        passo = passo * 10 if passo < 10 else passo
        nuovo = attuale + passo if azione == "alza_volume" else attuale - passo
    nuovo = max(0, min(100, nuovo))
    await backend.imposta_volume(nuovo)
    dopo = livello_volume(nuovo)
    if attuale is None:
        return rispondi(f"Volume: {dopo} su 10 ({nuovo}%)", f"Volume a {dopo}.")
    return rispondi(f"Volume: {livello_volume(attuale)} → {dopo} su 10 ({attuale}% → {nuovo}%)", f"Volume a {dopo}.")


def percentuale_volume(valore: int) -> int:
    """Valore chiesto dall'utente in percentuale: da 0 a 10 è la scala dell'Echo (2 = 20%), oltre è già in %."""
    v = int(valore)
    return v * 10 if 0 <= v <= 10 else v


def livello_volume(percentuale: int) -> int:
    """Volume da dire all'utente, sulla scala 0-10 dell'Echo (20% = 2, 25% = 3)."""
    return int(percentuale / 10 + 0.5)


async def _stato() -> str:
    L = LETTORE
    try:
        fuori = await L.fuori_coda()
    except UserError:
        fuori = None  # bridge non raggiungibile: lo dice il resto della risposta
    if fuori is not None:
        backend, s = fuori
        titolo, in_pausa = s.get("title") or "musica senza titolo", s["state"] == "paused"
        with contextlib.suppress(UserError):
            s["volume"] = await backend.volume()
        vol = "non noto" if s.get("volume") is None else f"{livello_volume(s['volume'])} su 10"
        dettagli = (
            f"{'Radio' if s.get('live') or L.diretta else 'In riproduzione'}: {titolo}\n"
            f"Stato: {'in pausa' if in_pausa else 'in riproduzione'} · volume {vol}\nEcho: {backend.nome}"
        )
        frase = f"È in pausa {titolo}." if in_pausa else f"Sta suonando {titolo}."
        return rispondi(dettagli, frase, se="se chiede cosa sta suonando")
    if L.backend is None or L.corrente is None:
        return rispondi("Nessuna musica in riproduzione.", "Non sta suonando niente.")
    try:
        st, pos, vol = await asyncio.gather(L.backend.stato(), L.backend.posizione(), L.backend.volume())
    except Exception as e:
        st, pos, vol = f"sconosciuto ({e})", "", None
    nomi = {
        "playing": "in riproduzione",
        "paused": "in pausa",
        "idle": "fermo",
        "finito": "fermo",
        "errore": "fermo",
        "fermato": "fermo",
        "attesa": "in caricamento",
        "altro": "l'Echo riproduce altro",
    }
    volume = "non noto" if vol is None else f"{livello_volume(vol)} su 10"
    righe = [
        f"{L.corrente.descr()}",
        f"Stato: {nomi.get(st, st)}{(' · ' + pos) if pos else ''} · volume {volume}",
        f"Echo: {L.backend.nome} · radio brani simili: {'sì' if L.radio else 'no'}",
    ]
    prossimi = L.coda[L.indice + 1 : L.indice + 11]
    if prossimi:
        righe.append("Prossimi:")
        righe.extend(f"  {i}. {b.descr()}" for i, b in enumerate(prossimi, 1))
    frase = (
        f"Sta suonando {nome_brano(L.corrente)}."
        if st in ("playing", "attesa")
        else f"È in pausa {nome_brano(L.corrente)}."
        if st == "paused"
        else "Non sta suonando niente."
    )
    return rispondi("\n".join(righe), frase, se="se chiede cosa sta suonando")
