"""Proxy filtrante: l'unica uscita di rete dei comandi dell'agente e del browser.

I comandi del terminale girano nella sandbox con una rete propria, senza accesso diretto né alla rete di casa né a
internet: per uscire passano da questo proxy (variabili HTTP_PROXY/HTTPS_PROXY). Anche il browser Chromium lo usa.

Per ogni connessione il proxy risolve il nome una volta sola, rifiuta gli indirizzi della rete locale
(router, NAS, Proxmox, Home Assistant...) e si collega proprio all'indirizzo verificato: così un DNS che cambia
risposta tra il controllo e la connessione ("DNS rebinding") non porta in rete locale.

Ascolta su due ingressi:
- un socket Unix (DATA_DIR/run/proxy.sock), montato nella sandbox; dentro la sandbox un piccolo inoltro lo espone
  come 127.0.0.1:3128;
- una porta TCP su 127.0.0.1, per il browser.
"""

import asyncio
import base64
import contextlib
import ipaddress
import os
from urllib.parse import unquote, urlparse

import requests

from nucleo import rete
from nucleo.configurazione import DATA_DIR, logger

CARTELLA_SOCKET = DATA_DIR / "run"
NOME_SOCKET = "proxy.sock"
PORTA_SANDBOX = 3128
_MAX_INTESTAZIONI = 64 * 1024


class _Rifiutato(Exception):
    pass


def _destinazione_consentita(host: str, porta: int) -> str | None:
    """Controlla host e porta; ritorna l'IP a cui collegarsi (None = usare il nome, es. dietro un proxy a monte)."""
    if not 0 < porta < 65536:
        raise _Rifiutato("porta non valida")
    ok, motivo = rete.url_consentito(f"http://{host}:{porta}/")
    if not ok:
        raise _Rifiutato(motivo)
    nome = host.strip("[]")
    with contextlib.suppress(ValueError):
        ipaddress.ip_address(nome)
        return nome  # IP numerico: già verificato da url_consentito
    try:
        ip = rete._ip_verificato(nome)
    except Exception as e:  # UserError: punta alla rete locale
        raise _Rifiutato(str(e)) from e
    if ip is None:
        raise _Rifiutato(f"impossibile risolvere {nome}")
    return ip


def _proxy_a_monte(host: str, porta: int, esplicito: str = "") -> str:
    """Proxy a monte da usare per questa destinazione (variabili d'ambiente del server), '' se nessuno."""
    schema = "http" if porta == 80 else "https"
    url = f"{schema}://{host}:{porta}/"
    if esplicito:
        return "" if requests.utils.should_bypass_proxies(url, no_proxy=None) else esplicito
    return requests.utils.select_proxy(url, requests.utils.get_environ_proxies(url)) or ""


async def _apri_tramite(monte: str, host: str, porta: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    p = urlparse(monte if "://" in monte else f"http://{monte}")
    r, w = await asyncio.wait_for(asyncio.open_connection(p.hostname, p.port or 8080), 15)
    richiesta = f"CONNECT {host}:{porta} HTTP/1.1\r\nHost: {host}:{porta}\r\n"
    if p.username:
        credenziali = f"{unquote(p.username)}:{unquote(p.password or '')}".encode()
        richiesta += f"Proxy-Authorization: Basic {base64.b64encode(credenziali).decode()}\r\n"
    w.write((richiesta + "\r\n").encode())
    await w.drain()
    risposta = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 20)
    prima_riga = risposta.split(b"\r\n", 1)[0].decode("latin-1")
    if " 200" not in prima_riga:
        w.close()
        raise OSError(f"il proxy a monte ha rifiutato la connessione: {prima_riga}")
    return r, w


async def _tubo(da: asyncio.StreamReader, a: asyncio.StreamWriter) -> None:
    try:
        while dati := await da.read(65536):
            a.write(dati)
            await a.drain()
        if a.can_write_eof():
            a.write_eof()
    except Exception:
        with contextlib.suppress(Exception):
            a.close()


async def _rispondi(w: asyncio.StreamWriter, stato: str, testo: str) -> None:
    corpo = (testo + "\n").encode()
    w.write(
        f"HTTP/1.1 {stato}\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: {len(corpo)}\r\n"
        f"Connection: close\r\n\r\n".encode()
        + corpo
    )
    with contextlib.suppress(Exception):
        await w.drain()
    w.close()


class ProxyFiltrante:
    def __init__(self) -> None:
        self._server_unix: asyncio.Server | None = None
        self._server_tcp: asyncio.Server | None = None
        self._lock = asyncio.Lock()
        self.porta_tcp = 0
        self.proxy_a_monte_browser = ""

    @property
    def cartella_socket(self):
        return CARTELLA_SOCKET

    async def avvia(self) -> None:
        async with self._lock:
            if self._server_unix is not None:
                return
            CARTELLA_SOCKET.mkdir(parents=True, exist_ok=True)
            os.chmod(CARTELLA_SOCKET, 0o700)
            percorso = CARTELLA_SOCKET / NOME_SOCKET
            with contextlib.suppress(FileNotFoundError):
                percorso.unlink()
            self._server_unix = await asyncio.start_unix_server(self._gestisci, path=str(percorso))
            self._server_tcp = await asyncio.start_server(self._gestisci_browser, "127.0.0.1", 0)
            self.porta_tcp = self._server_tcp.sockets[0].getsockname()[1]
            logger.info(f"Proxy filtrante attivo (browser su 127.0.0.1:{self.porta_tcp}, sandbox su {percorso})")

    async def chiudi(self) -> None:
        for server in (self._server_unix, self._server_tcp):
            if server is not None:
                server.close()
        self._server_unix = self._server_tcp = None

    async def _gestisci_browser(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        await self._gestisci(r, w, self.proxy_a_monte_browser)

    async def _gestisci(self, r: asyncio.StreamReader, w: asyncio.StreamWriter, monte_esplicito: str = "") -> None:
        try:
            testa = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 30)
        except (asyncio.LimitOverrunError, asyncio.IncompleteReadError, TimeoutError, ConnectionError):
            w.close()
            return
        if len(testa) > _MAX_INTESTAZIONI:
            await _rispondi(w, "431 Request Header Fields Too Large", "intestazioni troppo lunghe")
            return
        riga = testa.split(b"\r\n", 1)[0].decode("latin-1")
        parti = riga.split()
        if len(parti) != 3:
            await _rispondi(w, "400 Bad Request", "richiesta non valida")
            return
        metodo, destinazione, _ = parti
        if metodo.upper() == "CONNECT":
            host, _, porta_s = destinazione.rpartition(":")
            inoltro = b""
        else:
            p = urlparse(destinazione)
            if p.scheme != "http" or not p.hostname:
                await _rispondi(w, "400 Bad Request", "solo richieste http:// assolute o CONNECT")
                return
            # al server si manda la forma relativa ("GET /percorso"), quella che si aspetta da un client diretto
            # e una richiesta per connessione ("Connection: close"): le successive passano di nuovo dal controllo
            relativo = (p.path or "/") + (f"?{p.query}" if p.query else "")
            righe = [f"{metodo} {relativo} {parti[2]}"]
            for r_int in testa.decode("latin-1").split("\r\n")[1:]:
                nome = r_int.split(":", 1)[0].strip().lower()
                if r_int and nome not in ("connection", "proxy-connection", "keep-alive", "proxy-authorization"):
                    righe.append(r_int)
            righe.append("Connection: close")
            inoltro = ("\r\n".join(righe) + "\r\n\r\n").encode("latin-1")
            host, porta_s = p.hostname, str(p.port or 80)
        try:
            porta = int(porta_s)
            ip = await asyncio.to_thread(_destinazione_consentita, host, porta)
        except (ValueError, _Rifiutato) as e:
            if host != rete.HOST_WORKSPACE:  # il browser ci prova da sé, ma quelle richieste le serve il server
                logger.warning(f"[rete] connessione bloccata verso {host}:{porta_s}: {e}")
            await _rispondi(w, "403 Forbidden", f"Destinazione non consentita ({host}): {e}")
            return
        try:
            monte = _proxy_a_monte(host, porta, monte_esplicito)
            if monte:
                ur, uw = await _apri_tramite(monte, host.strip("[]"), porta)
            else:
                ur, uw = await asyncio.wait_for(asyncio.open_connection(ip, porta), 15)
        except Exception as e:
            await _rispondi(w, "502 Bad Gateway", f"Connessione a {host}:{porta} non riuscita: {e}")
            return
        if metodo.upper() == "CONNECT":
            w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        else:
            uw.write(inoltro)
        await asyncio.gather(_tubo(r, uw), _tubo(ur, w))
        for scrittore in (w, uw):
            with contextlib.suppress(Exception):
                scrittore.close()


PROXY = ProxyFiltrante()

# Inoltro dentro la sandbox: 127.0.0.1:3128 -> socket Unix del proxy. Gira staccato dal comando dell'agente
# (non è un suo figlio, così un "wait" nel comando non lo aspetta) e muore con la sandbox.
CODICE_INOLTRO = r"""
import asyncio
SOCK = "/run/mcp-rete/proxy.sock"
async def tubo(r, w):
    try:
        while True:
            d = await r.read(65536)
            if not d:
                break
            w.write(d)
            await w.drain()
        if w.can_write_eof():
            w.write_eof()
    except Exception:
        w.close()
async def gestisci(r, w):
    try:
        ur, uw = await asyncio.open_unix_connection(SOCK)
    except Exception:
        w.close()
        return
    await asyncio.gather(tubo(r, uw), tubo(ur, w))
    w.close()
    uw.close()
async def main():
    s = await asyncio.start_server(gestisci, "127.0.0.1", 3128)
    open("/tmp/.rete-pronta", "w").close()
    async with s:
        await s.serve_forever()
asyncio.run(main())
"""

SCRIPT_AVVIO = (
    '( "$2" -I -S -c "$3" </dev/null >/dev/null 2>&1 & ); '
    "for _ in $(seq 150); do [ -e /tmp/.rete-pronta ] && break; sleep 0.02; done; "
    'exec bash -c "$1"'
)
