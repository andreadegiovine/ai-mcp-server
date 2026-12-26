"""Browser Chromium (Playwright) condiviso dai tool web: sessione persistente e anti-SSRF."""

import asyncio
import contextlib
import mimetypes
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse

from nucleo.configurazione import DATA_DIR, TZ_NAME, env_int, env_str, logger
from nucleo.proxy_rete import PROXY
from nucleo.rete import HOST_WORKSPACE, USER_AGENT, controlla_url, url_consentito
from nucleo.server import FUNZIONALITA, UserError
from nucleo.workspace import percorso_workspace, relativo

try:
    from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright
except ImportError:  # pragma: no cover
    async_playwright = None


CHROMIUM_PATH = env_str("CHROMIUM_PATH")
BROWSER_PROXY = env_str("BROWSER_PROXY")  # proxy a monte del browser; vuoto = quello di sistema (HTTPS_PROXY)
BROWSER_MAX_PAGES = env_int("BROWSER_MAX_PAGES", 3)
PLAYWRIGHT_DISPONIBILE = async_playwright is not None
FUNZIONALITA["web"] = PLAYWRIGHT_DISPONIBILE

# File della conversazione aperti nel browser (mock, pagine generate, report HTML): il browser li vede su questo
# indirizzo, che non esiste in rete. Le richieste verso di esso le serve il server leggendo la cartella della
# conversazione, così funzionano anche CSS, script e immagini con percorsi relativi, senza esporre nulla.
ORIGINE_WORKSPACE = f"https://{HOST_WORKSPACE}"
BROWSER_FILE_MAX_MB = env_int("BROWSER_FILE_MAX_MB", 50)


def e_url_workspace(url: str) -> bool:
    try:
        return (urlparse(url).hostname or "") == HOST_WORKSPACE
    except ValueError:
        return False


# estensioni che indicano un file anche se il file non c'è (per dire "non trovato" invece di cercarlo online)
_ESTENSIONI_PAGINA = {".html", ".htm", ".svg", ".pdf", ".png", ".jpg", ".jpeg", ".txt", ".json", ".xml", ".csv"}


def _sembra_percorso(v: str, base: Path) -> bool:
    if v.startswith(("/", "./", "../", "~")) or (base / v).exists():
        return True
    primo = v.split("/", 1)[0]
    return "." not in primo or ("/" not in v and Path(primo).suffix.lower() in _ESTENSIONI_PAGINA)


def url_o_file(valore: str, base: Path | None) -> str:
    """
    URL da aprire nel browser: un indirizzo web (verificato anti-SSRF) oppure un file della cartella della
    conversazione, indicato come percorso ('mock/index.html', '/percorso/assoluto') o come file://.
    """
    v = (valore or "").strip()
    percorso = None
    if e_url_workspace(v):
        percorso = unquote(urlparse(v).path).lstrip("/") or "."
    elif v.lower().startswith("file:"):
        percorso = unquote(urlparse(v).path)
    elif "://" not in v and base is not None and _sembra_percorso(v, base):
        percorso = v
    if percorso is None:
        return controlla_url(v)
    if base is None:
        raise UserError(
            f"Non apro {v[:80]}: per un file locale indica id_conversazione, il file va cercato nella sua cartella."
        )
    p = percorso_workspace(percorso, base)
    if p.is_dir() and (p / "index.html").is_file():
        p = p / "index.html"
    if not p.is_file():
        raise UserError(f"File non trovato nella cartella della conversazione: {percorso}")
    return f"{ORIGINE_WORKSPACE}/{quote(relativo(p, base))}"


async def servi_da_workspace(route, base: Path) -> None:
    """Risponde a una richiesta verso ORIGINE_WORKSPACE con il file della cartella (solo lettura, niente fuori)."""
    req = route.request
    if req.method.upper() not in ("GET", "HEAD"):
        await route.fulfill(status=405, content_type="text/plain", body="Metodo non consentito")
        return
    rel = unquote(urlparse(req.url).path).lstrip("/") or "."
    try:
        p = percorso_workspace(rel, base)
    except UserError:
        await route.fulfill(status=403, content_type="text/plain", body="Fuori dalla cartella della conversazione")
        return
    if p.is_dir():
        p = p / "index.html"
    if not p.is_file():
        await route.fulfill(status=404, content_type="text/plain", body="File non trovato")
        return
    if p.stat().st_size > BROWSER_FILE_MAX_MB * 1024 * 1024:
        await route.fulfill(status=413, content_type="text/plain", body="File troppo grande")
        return
    tipo = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    if tipo.startswith("text/") or tipo in ("application/javascript", "application/json", "image/svg+xml"):
        tipo += "; charset=utf-8"
    await route.fulfill(path=str(p), content_type=tipo, headers={"Cache-Control": "no-store"})


class BrowserManager:
    def __init__(self) -> None:
        self._pw: "Playwright" | None = None
        self._browser: "Browser" | None = None
        self._context: "BrowserContext" | None = None
        self._lock = asyncio.Lock()
        self._sem: asyncio.Semaphore | None = None
        self._stato_file = DATA_DIR / "browser_state.json"
        self._eseguibile: Path | None = None

    async def stato(self) -> str:
        """'ok' se il browser è aperto e risponde, o se non serve ancora ma è installato; altrimenti il problema."""
        if self._browser is not None and self._browser.is_connected():
            ctx = await self._browser.new_context()  # un processo bloccato risulta collegato ma non risponde
            await ctx.close()
            return "ok"
        if CHROMIUM_PATH:
            return "ok" if Path(CHROMIUM_PATH).is_file() else "non installato"
        if self._eseguibile is None:
            async with async_playwright() as pw:
                self._eseguibile = Path(pw.chromium.executable_path)
        return "ok" if self._eseguibile.is_file() else "non installato"

    async def _avvia(self) -> "BrowserContext":
        if async_playwright is None:
            raise UserError("Playwright non installato (pip install playwright && playwright install chromium)")
        logger.info("Avvio sessione browser Playwright...")
        self._pw = await async_playwright().start()
        opzioni: dict[str, Any] = {
            "headless": True,
            "args": [
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
            ],
        }
        if CHROMIUM_PATH:
            opzioni["executable_path"] = CHROMIUM_PATH
        # Tutto il traffico del browser passa dal proxy filtrante, che verifica l'indirizzo di ogni connessione
        # (niente rete locale, anche con il DNS rebinding) e inoltra a BROWSER_PROXY o al proxy di sistema.
        await PROXY.avvia()
        PROXY.proxy_a_monte_browser = BROWSER_PROXY
        opzioni["proxy"] = {"server": f"http://127.0.0.1:{PROXY.porta_tcp}"}
        try:
            self._browser = await self._pw.chromium.launch(**opzioni)
        except Exception as e:
            with contextlib.suppress(Exception):
                await self._pw.stop()
            self._pw = None
            if "doesn't exist" in str(e) or "does not exist" in str(e):
                percorso = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")
                comando = (
                    f"PLAYWRIGHT_BROWSERS_PATH={percorso} " if percorso else ""
                ) + f"{Path(sys.executable).parent / 'playwright'} install chromium"
                logger.error(f"Browser Chromium non installato per questa versione di Playwright. Esegui: {comando}")
                raise UserError(
                    "Il browser del server non è installato (probabilmente Playwright è stato "
                    f"aggiornato). L'amministratore deve eseguire: {comando}"
                )
            raise
        ctx_opts = self._opzioni_contesto()
        if self._stato_file.is_file():
            ctx_opts["storage_state"] = str(self._stato_file)
        try:
            self._context = await self._browser.new_context(**ctx_opts)
        except Exception:
            ctx_opts.pop("storage_state", None)
            self._context = await self._browser.new_context(**ctx_opts)
        await self._prepara_contesto(self._context)
        logger.info("Sessione browser pronta.")
        return self._context

    @staticmethod
    def _opzioni_contesto() -> dict[str, Any]:
        return dict(
            user_agent=USER_AGENT,
            viewport={"width": 1366, "height": 900},
            locale="it-IT",
            timezone_id=TZ_NAME,
            accept_downloads=False,
            service_workers="block",  # le loro richieste non passerebbero dai filtri
            extra_http_headers={"Accept-Language": "it-IT,it;q=0.9,en;q=0.8"},
        )

    async def _prepara_contesto(self, ctx: "BrowserContext") -> None:
        await ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
        await ctx.route("**/*", self._filtro_richieste)  # anti-SSRF su ogni richiesta della pagina

    async def contesto_isolato(self) -> "BrowserContext":
        """Contesto separato (cookie e storage propri), mai salvato su disco: va chiuso da chi lo crea."""
        await self.contesto()  # avvia il browser se serve
        ctx = await self._browser.new_context(**self._opzioni_contesto())
        await self._prepara_contesto(ctx)
        return ctx

    @staticmethod
    async def _filtro_richieste(route) -> None:
        url = route.request.url
        if url.startswith(("data:", "blob:", "about:")):
            await route.continue_()
            return
        if e_url_workspace(url):  # servito solo dalle pagine aperte per una conversazione (vedi pagina(base=...))
            await route.abort("blockedbyclient")
            return
        ok, motivo = await asyncio.to_thread(url_consentito, url)
        if not ok:
            logger.warning(f"Richiesta browser bloccata: {url} ({motivo})")
            await route.abort("blockedbyclient")
        else:
            await route.continue_()

    async def contesto(self) -> "BrowserContext":
        async with self._lock:
            if self._context is not None and self._browser is not None and self._browser.is_connected():
                return self._context
            await self._chiudi_interno(salva=False)
            return await self._avvia()

    @contextlib.asynccontextmanager
    async def pagina(self, blocca_media: bool = True, base: Path | None = None):
        """Pagina temporanea del contesto condiviso; con 'base' apre anche i file di quella cartella."""
        if self._sem is None:
            self._sem = asyncio.Semaphore(BROWSER_MAX_PAGES)
        async with self._sem:
            ctx = await self.contesto()
            page = await ctx.new_page()
            if blocca_media:

                async def _blocca(route):
                    if route.request.resource_type in ("media", "font"):
                        await route.abort()
                    else:
                        await route.fallback()

                await page.route("**/*", _blocca)
            if base is not None:  # registrata per ultima: ha la precedenza sulle altre per quell'indirizzo
                await page.route(f"{ORIGINE_WORKSPACE}/**", lambda route: servi_da_workspace(route, base))
            try:
                yield page
            finally:
                with contextlib.suppress(Exception):
                    await page.close()

    async def _chiudi_interno(self, salva: bool = True) -> None:
        try:
            if self._context is not None:
                if salva:
                    with contextlib.suppress(Exception):
                        await self._context.storage_state(path=str(self._stato_file))
                await self._context.close()
            if self._browser is not None:
                await self._browser.close()
            if self._pw is not None:
                await self._pw.stop()
        except Exception as e:
            logger.warning(f"Errore chiusura browser: {e}")
        finally:
            self._context = self._browser = self._pw = None

    async def chiudi(self) -> None:
        async with self._lock:
            await self._chiudi_interno(salva=True)


BROWSER = BrowserManager()


async def accetta_cookie(page: "Page") -> None:
    """Chiude i banner cookie più comuni (Google, Bing, generici)."""
    selettori = [
        "#L2AGLb",
        "button:has-text('Accetta tutto')",
        "button:has-text('Accetta tutti')",
        "button:has-text('Accept all')",
        "#bnp_btn_accept",
        "button:has-text('Accetta')",
        "button:has-text('Accetto')",
        "button#onetrust-accept-btn-handler",
    ]
    for frame in [page.main_frame, *page.frames[1:4]]:
        for sel in selettori:
            try:
                btn = frame.locator(sel).first
                if await btn.is_visible(timeout=400):
                    await btn.click(timeout=1500)
                    await page.wait_for_timeout(500)
                    logger.info(f"Banner cookie chiuso ({sel})")
                    return
            except Exception:
                continue
