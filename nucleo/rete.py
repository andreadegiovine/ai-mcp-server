"""Rete: controllo degli URL (anti-SSRF), download sicuri e conversione delle immagini."""

import base64
import contextlib
import io
import ipaddress
import os
import socket
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
import urllib3
from mcp.types import ImageContent
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from nucleo.avanzamento import attivo as avanzamento_attivo
from nucleo.avanzamento import avanza
from nucleo.configurazione import env_bool
from nucleo.server import UserError

try:
    from PIL import Image as PILImage
except ImportError:  # pragma: no cover
    PILImage = None


WEB_ALLOW_PRIVATE_URLS = env_bool("WEB_ALLOW_PRIVATE_URLS", False)
# Indirizzo interno con cui il browser apre i file della conversazione (vedi nucleo/browser.py): non esiste in rete
HOST_WORKSPACE = "workspace.invalid"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# --- Rete: controllo URL (anti-SSRF) e download sicuri --------------------------------
HTTP = requests.Session()
HTTP.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "it-IT,it;q=0.9,en;q=0.8"})
HTTP.mount(
    "https://",
    HTTPAdapter(
        max_retries=Retry(
            total=2, backoff_factor=0.5, status_forcelist=(502, 503, 504), allowed_methods=("GET", "HEAD")
        )
    ),
)


_CACHE_HOST: dict[str, tuple[float, bool]] = {}
_CACHE_HOST_SECONDI = 60


def _host_privato(host: str) -> bool:
    """True se il nome punta alla rete locale. Risultato in cache per un minuto (i DNS cambiano)."""
    host = host.strip("[]").lower()
    voce = _CACHE_HOST.get(host)
    if voce and voce[0] > time.monotonic():
        return voce[1]
    esito = _calcola_host_privato(host)
    if len(_CACHE_HOST) > 2048:
        _CACHE_HOST.clear()
    _CACHE_HOST[host] = (time.monotonic() + _CACHE_HOST_SECONDI, esito)
    return esito


def _calcola_host_privato(host: str) -> bool:
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local") or host.endswith(".internal"):
        return True
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError, OSError):
        return False  # non risolvibile localmente (es. dietro proxy): verrà gestito dalla richiesta
    for info in infos:
        with contextlib.suppress(ValueError):
            if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global:
                return True
    return False


def url_consentito(url: str) -> tuple[bool, str]:
    try:
        p = urlparse(url)
    except Exception:
        return False, "URL non valido"
    if p.scheme not in ("http", "https"):
        return False, f"schema '{p.scheme}' non consentito (solo http/https)"
    if not p.hostname:
        return False, "host mancante"
    if not WEB_ALLOW_PRIVATE_URLS and _host_privato(p.hostname):
        return False, "indirizzi di rete locale non consentiti (imposta WEB_ALLOW_PRIVATE_URLS=true per abilitarli)"
    return True, ""


def controlla_url(url: str) -> str:
    url = (url or "").strip()
    if url and "://" not in url:
        url = "https://" + url
    ok, motivo = url_consentito(url)
    if not ok:
        raise UserError(f"URL rifiutato ({url}): {motivo}")
    return url


def _ip_verificato(host: str) -> str | None:
    """
    Risolve il nome una sola volta e verifica tutti gli indirizzi: la connessione userà proprio quello verificato,
    così un DNS che cambia risposta tra il controllo e la connessione ("DNS rebinding") non porta in rete locale.
    None = host già numerico o non risolvibile localmente (lo gestisce la richiesta).
    """
    nome = host.strip("[]")
    with contextlib.suppress(ValueError):
        ipaddress.ip_address(nome)
        return None
    try:
        indirizzi = [info[4][0].split("%")[0] for info in socket.getaddrinfo(nome, None, type=socket.SOCK_STREAM)]
    except (OSError, UnicodeError):
        return None
    if not WEB_ALLOW_PRIVATE_URLS:
        for ip in indirizzi:
            if not ipaddress.ip_address(ip).is_global:
                raise UserError(f"URL rifiutato: {nome} punta a un indirizzo di rete locale ({ip}).")
    return indirizzi[0] if indirizzi else None


class _AdapterIPFisso(HTTPAdapter):
    """Si collega all'IP già verificato, con il nome originale per l'header Host e per TLS (SNI e certificato)."""

    def __init__(self, host: str, ip: str):
        self.host, self.ip = host, ip
        super().__init__(max_retries=0)

    def send(self, request, **kwargs):
        parti = urlparse(request.url)
        netloc_ip = f"[{self.ip}]" if ":" in self.ip else self.ip
        if parti.port:
            netloc_ip += f":{parti.port}"
        request.headers["Host"] = parti.netloc.rsplit("@", 1)[-1]
        request.url = parti._replace(netloc=netloc_ip).geturl()
        if parti.scheme == "https":
            self.poolmanager.connection_pool_kw["server_hostname"] = self.host
            self.poolmanager.connection_pool_kw["assert_hostname"] = self.host
        return super().send(request, **kwargs)


def richiesta_sicura(metodo: str, url: str, **kwargs) -> requests.Response:
    """Richiesta HTTP verso un URL già controllato, collegandosi all'IP verificato (anti DNS rebinding)."""
    host = urlparse(url).hostname or ""
    # solo il proxy che si applica davvero a questo URL (NO_PROXY e le altre variabili non contano)
    proxy = requests.utils.select_proxy(url, requests.utils.get_environ_proxies(url))
    ip = None if proxy else _ip_verificato(host)
    if ip is None:
        return HTTP.request(metodo, url, **kwargs)  # IP numerico o tramite proxy: risolve il proxy
    with requests.Session() as sessione:
        sessione.headers.update(HTTP.headers)
        sessione.trust_env = False
        adapter = _AdapterIPFisso(host, ip)
        sessione.mount("http://", adapter)
        sessione.mount("https://", adapter)
        return sessione.request(metodo, url, **kwargs)


def _mb(byte: int) -> str:
    return f"{byte / 1024 / 1024:.1f}".replace(".", ",")


def _pezzi(r: requests.Response):
    """Il corpo della risposta appena arriva (iter_content aspetterebbe di riempire ogni pezzo)."""
    try:
        while pezzo := r.raw.read1(64 * 1024, decode_content=True):
            yield pezzo
    except (TimeoutError, urllib3.exceptions.HTTPError) as e:
        raise requests.exceptions.ConnectionError(e) from e


def _apri_senza_collegamenti(percorso: str, flag: int) -> int:
    return os.open(percorso, flag | os.O_NOFOLLOW, 0o666)


def http_get(
    url: str,
    *,
    max_bytes: int = 10 * 1024 * 1024,
    timeout: float = 15,
    headers: dict | None = None,
    verso_file: Path | None = None,
    avanzamento: str = "",
    tempo_max: float = 120,
) -> tuple[bytes, dict, str]:
    """
    GET con controllo SSRF su ogni redirect, limite di dimensione e di tempo totale ('timeout' vale invece per ogni
    singola attesa: un sito che manda un byte ogni tanto non lo supererebbe mai). Con 'avanzamento' (es. "Scarico
    il PDF") segnala i byte ricevuti al client che lo segue: «Scarico il PDF da example.com: 3,1 di 12 MB».
    """
    for _ in range(6):
        url = controlla_url(url)
        r = richiesta_sicura("GET", url, headers=headers, timeout=timeout, stream=True, allow_redirects=False)
        if r.is_redirect or r.status_code in (301, 302, 303, 307, 308):
            nuovo = r.headers.get("location")
            r.close()
            if not nuovo:
                raise UserError("Redirect senza destinazione")
            url = urljoin(url, nuovo)
            continue
        try:
            r.raise_for_status()
            dichiarati = int(r.headers.get("content-length") or 0)
            if dichiarati and dichiarati > max_bytes:
                raise UserError(f"File troppo grande ({dichiarati / 1e6:.1f} MB, limite {max_bytes / 1e6:.0f} MB)")
            letti = 0
            scadenza = time.monotonic() + tempo_max
            buf = io.BytesIO()
            # O_NOFOLLOW: se al posto del file c'è un collegamento non si scrive da un'altra parte
            fh = open(verso_file, "wb", opener=_apri_senza_collegamenti) if verso_file else None
            segui = avanzamento and avanzamento_attivo()
            if segui:
                avanza(f"{avanzamento} da {urlparse(url).hostname}", 0, dichiarati or None)
            try:
                for chunk in _pezzi(r):
                    if time.monotonic() > scadenza:
                        raise UserError(f"Il sito è troppo lento: interrotto dopo {tempo_max:.0f} secondi.")
                    letti += len(chunk)
                    if letti > max_bytes:
                        raise UserError(f"File troppo grande (limite {max_bytes / 1e6:.0f} MB)")
                    (fh or buf).write(chunk)
                    if segui:
                        quanto = f"{_mb(letti)} di {_mb(dichiarati)} MB" if dichiarati else f"{_mb(letti)} MB"
                        avanza(f"{avanzamento} da {urlparse(url).hostname}: {quanto}", letti, dichiarati or None)
            finally:
                if fh:
                    fh.close()
            return buf.getvalue(), dict(r.headers), url
        finally:
            r.close()
    raise UserError("Troppi redirect")


def immagine_a_contenuto(dati: bytes, max_lato: int = 768) -> ImageContent:
    """Ridimensiona e converte un'immagine in ImageContent JPEG (base64)."""
    if PILImage is None:
        raise UserError("Pillow non installato: impossibile elaborare immagini")
    with PILImage.open(io.BytesIO(dati)) as img:
        img.seek(0)
        if img.mode in ("RGBA", "LA", "P"):
            img = img.convert("RGBA")
            sfondo = PILImage.new("RGB", img.size, (255, 255, 255))
            sfondo.paste(img, mask=img.split()[-1])
            img = sfondo
        else:
            img = img.convert("RGB")
        img.thumbnail((max_lato, max_lato))
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=80, optimize=True)
    return ImageContent(type="image", data=base64.b64encode(out.getvalue()).decode(), mimeType="image/jpeg")
