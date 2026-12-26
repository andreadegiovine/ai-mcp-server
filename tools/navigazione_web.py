"""Strumenti: navigazione interattiva con una sessione browser persistente (navigare come un utente reale).

Ogni conversazione ha un proprio contesto del browser: cookie, login e storage non si mescolano tra conversazioni
né con gli altri strumenti web, e non vengono mai salvati su disco. Le sessioni inattive si chiudono da sole.
Inviare dati a un sito (un modulo in POST, o dati scritti dall'agente spediti con una richiesta diversa da GET)
richiede sempre la conferma dell'utente.
"""

import asyncio
import contextlib
import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus, urlparse

from mcp.server.fastmcp import Context
from mcp.types import TextContent

from nucleo.avanzamento import avanza
from nucleo.browser import (
    BROWSER,
    PLAYWRIGHT_DISPONIBILE,
    accetta_cookie,
    e_url_workspace,
    servi_da_workspace,
    url_o_file,
)
from nucleo.configurazione import env_int, logger
from nucleo.invii import chiedi_conferma, prendi_attesa, registra_invio
from nucleo.rete import immagine_a_contenuto
from nucleo.server import UserError, tool
from nucleo.utilita import now
from nucleo.workspace import IdConversazione, cartella_lavoro, relativo, sottocartella

try:
    from playwright.async_api import Page
    from playwright.async_api import TimeoutError as PlaywrightTimeout
except ImportError:  # pragma: no cover
    Page = Any  # type: ignore[misc,assignment]
    PlaywrightTimeout = TimeoutError  # type: ignore[misc,assignment]

NAVIGA_TIMEOUT_INATTIVITA = env_int("NAVIGA_TIMEOUT_INATTIVITA", 10)  # minuti
# sessioni di navigazione aperte in tutto (ognuna con il suo contesto); si aggiungono alle BROWSER_MAX_PAGES
# pagine temporanee degli altri strumenti web
NAVIGA_MAX_PAGINE = env_int("NAVIGA_MAX_PAGINE", 3)
NAVIGA_TESTO_CHARS = env_int("NAVIGA_TESTO_CHARS", 4000)
NAVIGA_ELEMENTI_MAX = 40
INTERVALLO_PULIZIA = 60  # secondi tra un controllo delle sessioni inattive e il successivo
_LARGHEZZA = 1366
_METODI_SENZA_DATI = {"GET", "HEAD", "OPTIONS"}
_AZIONI = ("clicca", "scrivi", "premi", "indietro", "avanti", "aggiorna", "scorri_giu", "scorri_su")

_JS_STATO = """(limite) => {
    const out = [];
    document.querySelectorAll('a, button, input, select, textarea, [role="button"]').forEach(el => {
        if (out.length >= limite) return;
        const r = el.getBoundingClientRect();
        if (r.width === 0 && r.height === 0) return;
        const testo = (el.innerText || el.value || el.placeholder || el.getAttribute('aria-label') || '')
            .trim().replace(/\\s+/g, ' ').slice(0, 80);
        const href = el.href ? el.href.slice(0, 200) : '';
        out.push(el.tagName.toLowerCase() + (testo ? ': ' + testo : '') + (href ? ' -> ' + href : ''));
    });
    return { testo: document.body ? document.body.innerText : '', elementi: out };
}"""

# Il click su questo elemento (o Invio nel campo attivo, se el è null) invierebbe un modulo in POST?
# Restituisce indirizzo e campi del modulo (password e campi nascosti esclusi dall'anteprima), altrimenti null.
_JS_INVIO_MODULO = """(el) => {
    const a = el || document.activeElement;
    if (!a) return null;
    if (el) {
        const invio = a.matches('button:not([type]), button[type="submit"], input[type="submit"], input[type="image"]');
        if (!invio) return null;
    } else if (a.tagName === 'TEXTAREA') {
        return null;
    }
    const f = a.form;
    if (!f || f.method !== 'post') return null;
    const campi = [];
    for (const e of f.elements) {
        if (!e.name || ['submit', 'button', 'image', 'reset', 'hidden', 'file'].includes(e.type)) continue;
        if (['checkbox', 'radio'].includes(e.type) && !e.checked) continue;
        campi.push(e.name + ': ' + (e.type === 'password' ? '(password nascosta)' : String(e.value).slice(0, 80)));
    }
    return { indirizzo: f.action, campi };
}"""


class _Sessione:
    """Contesto e pagina di una conversazione, mantenuti vivi tra le chiamate."""

    def __init__(self, contesto, page: "Page", base: Path):
        self.contesto = contesto
        self.page = page
        self.precedenti: list[Page] = []  # pagine da cui si è aperta una nuova scheda (per tornare indietro)
        self.scheda_in_arrivo = False
        self.base = base  # cartella della conversazione: i suoi file si aprono su ORIGINE_WORKSPACE
        self.lock = asyncio.Lock()
        self.ultima_attivita = time.monotonic()
        self.scritti: list[str] = []  # testi inseriti dall'agente, non ancora inviati con conferma
        self.invio_consentito = False
        self.bloccata: dict | None = None  # richiesta con dati fermata in attesa di conferma

    def tocca(self) -> None:
        self.ultima_attivita = time.monotonic()

    @property
    def viva(self) -> bool:
        try:
            return not self.page.is_closed()
        except Exception:
            return False

    @property
    def scaduta(self) -> bool:
        return time.monotonic() - self.ultima_attivita > NAVIGA_TIMEOUT_INATTIVITA * 60

    def contiene_scritti(self, corpo: str) -> bool:
        for v in self.scritti:
            if any(forma in corpo for forma in (v, quote_plus(v), quote(v), json.dumps(v)[1:-1])):
                return True
        return False

    def nuova_scheda(self, page: "Page") -> None:
        """Un link ha aperto una nuova scheda: si continua lì, come farebbe un utente."""
        self.scheda_in_arrivo = False
        if not self.lock.locked() or len(self.precedenti) >= 5:  # non chiesta (pubblicità) o a catena
            asyncio.ensure_future(page.close())
            return
        self.precedenti.append(self.page)
        self.page = page
        page.on("close", lambda _: self._scheda_chiusa(page))

    def _scheda_chiusa(self, page: "Page") -> None:
        if self.page is page and self.precedenti:
            self.page = self.precedenti.pop()

    async def torna_alla_precedente(self) -> bool:
        """Chiude la scheda corrente e torna a quella da cui è stata aperta; False se non ce n'è."""
        if not self.precedenti:
            return False
        await self.page.close()  # l'evento 'close' rimette la pagina di prima
        return True

    async def chiudi(self) -> None:
        with contextlib.suppress(Exception):
            await self.contesto.close()


_SESSIONI: dict[str, _Sessione] = {}  # chiave: cartella di lavoro della conversazione
_CREAZIONE = asyncio.Lock()
_PULIZIA: asyncio.Task | None = None


def _chiave(id_conversazione: str | None) -> str:
    return str(cartella_lavoro(id_conversazione))


async def _filtro_richieste(route, s: _Sessione) -> None:
    """Niente media e font; ferma l'invio di dati al sito finché l'utente non conferma."""
    req = route.request
    if e_url_workspace(req.url):
        await servi_da_workspace(route, s.base)
        return
    if req.resource_type in ("media", "font"):
        await route.abort()
        return
    try:
        req.frame  # noqa: B018
    except Exception:  # la prima richiesta di una nuova scheda arriva prima che la pagina sia disponibile
        s.scheda_in_arrivo = True
    if req.method.upper() not in _METODI_SENZA_DATI and not s.invio_consentito:
        try:
            corpo = req.post_data or ""
        except Exception:
            corpo = ""
        if req.is_navigation_request() or s.contiene_scritti(corpo):
            logger.info(f"naviga: invio di dati a {req.url} fermato in attesa di conferma")
            s.bloccata = {"url": req.url, "metodo": req.method}
            s.scheda_in_arrivo = False
            await route.abort("blockedbyclient")
            return
    await route.fallback()  # poi il filtro anti-SSRF del contesto


async def _chiudi_sessione(chiave: str) -> bool:
    s = _SESSIONI.pop(chiave, None)
    if s is None:
        return False
    await s.chiudi()
    return True


async def _crea_sessione(chiave: str) -> _Sessione:
    for k in sorted(_SESSIONI, key=lambda k: _SESSIONI[k].ultima_attivita):
        if len(_SESSIONI) < NAVIGA_MAX_PAGINE:
            break
        logger.info(f"naviga: limite di {NAVIGA_MAX_PAGINE} sessioni raggiunto, chiudo la più vecchia ({k})")
        await _chiudi_sessione(k)
    contesto = await BROWSER.contesto_isolato()
    try:
        page = await contesto.new_page()
        s = _Sessione(contesto, page, Path(chiave))
        # sul contesto e non sulla pagina: valgono anche per le schede aperte dai link
        await contesto.route("**/*", lambda route: _filtro_richieste(route, s))
        contesto.on("page", s.nuova_scheda)
    except Exception:
        with contextlib.suppress(Exception):
            await contesto.close()
        raise
    _SESSIONI[chiave] = s
    _avvia_pulizia()
    return s


async def _sessione(chiave: str, crearla: bool = False) -> _Sessione | None:
    """La sessione della conversazione: chiusa se inattiva da troppo, creata se 'crearla' e assente."""
    async with _CREAZIONE:  # due chiamate insieme non creano due pagine per la stessa conversazione
        s = _SESSIONI.get(chiave)
        if s is not None and (not s.viva or s.scaduta):
            if s.viva:
                logger.info(f"naviga: sessione {chiave} inattiva da troppo tempo, la chiudo")
            await _chiudi_sessione(chiave)
            s = None
        if s is None and crearla:
            s = await _crea_sessione(chiave)
        return s


async def chiudi_inattive() -> int:
    """Chiude le sessioni scadute o morte (non quelle con un'azione in corso)."""
    chiuse = 0
    async with _CREAZIONE:
        for k, s in list(_SESSIONI.items()):
            if (not s.viva or s.scaduta) and not s.lock.locked():
                logger.info(f"naviga: chiudo la sessione inattiva {k}")
                await _chiudi_sessione(k)
                chiuse += 1
    return chiuse


async def _ciclo_pulizia() -> None:
    while _SESSIONI:
        await asyncio.sleep(INTERVALLO_PULIZIA)
        try:
            await chiudi_inattive()
        except Exception as e:  # pragma: no cover
            logger.warning(f"naviga: pulizia delle sessioni non riuscita: {e}")


def _avvia_pulizia() -> None:
    global _PULIZIA
    if _PULIZIA is None or _PULIZIA.done():
        _PULIZIA = asyncio.get_running_loop().create_task(_ciclo_pulizia())


async def chiudi_tutte() -> None:
    """Allo spegnimento del server."""
    if _PULIZIA is not None:
        _PULIZIA.cancel()
    for k in list(_SESSIONI):
        await _chiudi_sessione(k)


async def _aspetta_caricamento(page: "Page") -> None:
    avanza("Attendo il caricamento della pagina")
    with contextlib.suppress(Exception):
        await page.wait_for_load_state("domcontentloaded", timeout=5000)
    with contextlib.suppress(Exception):
        await page.wait_for_load_state("networkidle", timeout=6000)


async def _stato(page: "Page", screenshot: bool = False, base=None) -> list:
    """Testo della pagina, titolo, URL ed elementi interattivi; con screenshot anche l'immagine."""
    avanza("Leggo la pagina" + (" e scatto lo screenshot" if screenshot else ""))
    stato = await page.evaluate(_JS_STATO, NAVIGA_ELEMENTI_MAX)
    testo = (stato.get("testo") or "").strip()
    parti = [f"URL: {page.url}", f"Titolo: {await page.title()}", f"\n{testo[:NAVIGA_TESTO_CHARS]}"]
    if len(testo) > NAVIGA_TESTO_CHARS:
        parti[-1] += f"\n\n[Testo troncato a {NAVIGA_TESTO_CHARS} caratteri su {len(testo)}]"
    elementi = stato.get("elementi") or []
    if elementi:
        parti.append(f"Elementi interattivi visibili ({len(elementi)}):\n- " + "\n- ".join(elementi))
    risultato: list = [TextContent(type="text", text="\n".join(parti))]
    if screenshot:
        png = await page.screenshot()
        cartella = sottocartella("screenshot", base)
        nome = cartella / f"naviga_{now():%Y%m%d_%H%M%S}.png"

        await asyncio.to_thread(nome.write_bytes, png)
        risultato.insert(0, TextContent(type="text", text=f"Screenshot salvato in {relativo(nome, base)}."))
        risultato.append(immagine_a_contenuto(png, _LARGHEZZA))
    return risultato


async def _esegui(s: _Sessione, azione, *, screenshot: bool = False, base=None, consenti_invio: bool = False) -> list:
    """Esegue l'azione sulla pagina sotto lock e restituisce lo stato (una sola lettura) dopo l'azione."""
    async with s.lock:
        s.tocca()
        s.bloccata = None
        s.invio_consentito = consenti_invio
        try:
            try:
                await azione(s.page)
            except UserError:
                raise
            except PlaywrightTimeout as e:
                if s.bloccata is None:
                    dove = s.page.url if s.viva else "(pagina chiusa)"
                    raise UserError(f"Tempo scaduto durante l'azione ({e}). La pagina è rimasta su {dove}.") from e
            except Exception as e:
                if s.bloccata is None:  # un invio fermato fa fallire l'azione: non è un errore
                    raise UserError(f"Azione non riuscita: {type(e).__name__}: {e}") from e
            # la navigazione innescata dall'azione (es. Invio in un modulo) parte in modo asincrono:
            # una breve attesa evita di leggere il documento vecchio
            await asyncio.sleep(0.25)
            for _ in range(50):
                if not s.scheda_in_arrivo:
                    break
                await asyncio.sleep(0.2)
            s.scheda_in_arrivo = False
            for tentativo in range(3):
                await _aspetta_caricamento(s.page)
                try:
                    risultato = await _stato(s.page, screenshot, base)
                    break
                except Exception:
                    if tentativo == 2:
                        raise
                    await s.page.wait_for_timeout(500)
        finally:
            s.invio_consentito = False
            s.tocca()
        if consenti_invio:
            s.scritti.clear()  # inviati con il consenso dell'utente
        if s.bloccata is not None and s.page.url.startswith("chrome-error://"):
            with contextlib.suppress(Exception):  # la navigazione fermata lascia una pagina d'errore
                if await s.page.go_back(wait_until="domcontentloaded", timeout=10000) is None:
                    await s.torna_alla_precedente()
        return risultato


def _browser_disponibile() -> None:
    if not PLAYWRIGHT_DISPONIBILE:
        raise UserError("Playwright non disponibile: il browser del server non può navigare.")


async def _primo_visibile(locatori: list, attesa_ms: int):
    for loc in locatori:
        with contextlib.suppress(Exception):
            if await loc.first.is_visible(timeout=attesa_ms):
                return loc.first
    return None


async def _cliccabile(page: "Page", selettore: str, testo: str):
    locatori = [page.locator(selettore)] if selettore else []
    if testo:
        locatori += [
            page.get_by_role("button", name=testo),
            page.get_by_role("link", name=testo),
            page.get_by_text(testo),
        ]
    loc = await _primo_visibile(locatori, 2000)
    if loc is not None:
        return loc
    visibili = await page.evaluate(
        """() => [...document.querySelectorAll('a, button')].filter(e => {
            const r = e.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
        }).slice(0, 15).map(e => e.innerText.trim().slice(0, 60)).filter(Boolean)"""
    )
    dettaglio = "; elementi visibili: " + ", ".join(visibili) if visibili else ""
    raise UserError(
        f"Non trovo un elemento cliccabile per '{selettore or testo}'{dettaglio}. "
        "Controlla lo stato della pagina e riprova con il selettore o il testo giusto."
    )


async def _campo(page: "Page", selettore: str, testo: str):
    locatori = [page.locator(selettore)] if selettore else []
    if testo:
        nome = testo.replace("\\", "\\\\").replace('"', '\\"')
        locatori += [
            page.get_by_label(testo),
            page.get_by_placeholder(testo),
            page.get_by_role("textbox", name=testo),
            page.locator(f'[name="{nome}"]'),
        ]
    loc = await _primo_visibile(locatori, 1500)
    if loc is not None:
        return loc
    campi = await page.evaluate(
        """() => [...document.querySelectorAll('input, textarea, select')].filter(e => {
            const r = e.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
        }).slice(0, 10).map(e => e.name || e.placeholder || e.type)"""
    )
    dettaglio = "; campi presenti: " + ", ".join(campi) if campi else ""
    raise UserError(f"Non trovo il campo '{selettore or testo}'{dettaglio}.")


_FRASI_AZIONE = {
    "indietro": "Torno alla pagina precedente",
    "avanti": "Vado alla pagina successiva",
    "aggiorna": "Ricarico la pagina",
    "scorri_giu": "Scorro la pagina",
    "scorri_su": "Scorro la pagina",
    "clicca": "Clicco l'elemento",
    "scrivi": "Scrivo nel campo",
    "premi": "Premo il tasto",
}


def _crea_azione(azione: str, selettore: str, testo: str, valore: str, s: _Sessione):
    """La funzione che esegue l'azione sulla pagina (senza leggerne lo stato)."""

    async def esegui(page: "Page") -> None:
        avanza(_FRASI_AZIONE.get(azione, "Agisco sulla pagina"))  # mai il testo scritto: può essere una password
        if azione == "indietro":
            prima = page.url
            if await page.go_back(wait_until="domcontentloaded", timeout=25000) is None and page.url == prima:
                await s.torna_alla_precedente()  # inizio della cronologia di una nuova scheda
        elif azione == "avanti":
            await page.go_forward(wait_until="domcontentloaded", timeout=25000)
        elif azione == "aggiorna":
            await page.reload(wait_until="domcontentloaded", timeout=25000)
        elif azione in ("scorri_giu", "scorri_su"):
            await page.mouse.wheel(0, 800 if azione == "scorri_giu" else -800)
            await page.wait_for_timeout(300)
        elif azione == "clicca":
            await (await _cliccabile(page, selettore, testo)).click(timeout=8000)
        elif azione == "scrivi":
            await (await _campo(page, selettore, testo)).fill(valore, timeout=5000)
            if len(valore) >= 2:
                s.scritti = (s.scritti + [valore])[-20:]
        else:  # premi
            await page.keyboard.press(valore)

    return esegui


async def _invio_previsto(s: _Sessione, azione: str, selettore: str, testo: str, valore: str) -> dict | None:
    """Prima di agire: il click o l'Invio spedirebbero un modulo in POST?"""
    async with s.lock:
        with contextlib.suppress(Exception):
            if azione == "clicca":
                loc = await _cliccabile(s.page, selettore, testo)
                return await loc.evaluate(_JS_INVIO_MODULO)
            if azione == "premi" and valore.lower() in ("enter", "numpadenter"):
                return await s.page.evaluate(_JS_INVIO_MODULO, None)
    return None


async def _chiedi_invio(
    ctx: Context | None,
    s: _Sessione,
    chiave: str,
    dati_azione: dict,
    url_prima: str,
    invio: dict,
    id_conversazione: str | None = None,
) -> list | str:
    host = urlparse(invio.get("indirizzo") or url_prima).hostname or "sconosciuto"
    campi = invio.get("campi") or [f"testo scritto: {v}" for v in s.scritti]
    frase = f"Sto per inviare dei dati al sito {host}. Confermi?"
    anteprima = f"Pagina: {url_prima}\nDestinazione: {invio.get('indirizzo') or '(richiesta della pagina)'}\n" + (
        "\n".join(campi) if campi else "(nessun campo compilato)"
    )
    dati = {**dati_azione, "chiave": chiave, "url": url_prima, "host": host}
    attesa = await chiedi_conferma(ctx, "naviga_invio", dati, frase, anteprima, "naviga_azione", id_conversazione)
    if attesa is not None:
        return attesa
    return await _esegui_confermato(s, dati)


async def _esegui_confermato(s: _Sessione, dati: dict) -> list:
    registra_invio(f"NAVIGA {dati['host']} {dati['azione']} {dati['url']}")
    azione = _crea_azione(dati["azione"], dati["selettore"], dati["testo"], dati["valore"], s)
    return await _esegui(s, azione, consenti_invio=True)


@tool(
    "naviga_apri",
    title="Apri il browser",
    description=(
        "Apre un URL nella sessione di browser persistente dell'agente e ne restituisce testo, titolo ed elementi "
        "interattivi, SENZA chiudere la pagina: la sessione resta viva tra le chiamate, così puoi navigare come un "
        "utente con naviga_azione (clicca, scrivi, indietro...). Diverso da leggi_pagina_web, che estrae il testo "
        "e chiude. Ogni conversazione (id_conversazione) ha cookie e login propri, che non vengono salvati. La "
        "sessione si chiude da sola dopo qualche minuto di inattività o con naviga_azione(azione='chiudi'). "
        "Con screenshot=true "
        "restituisce anche l'immagine della pagina. Apre anche i file della cartella della conversazione (es. un "
        "mock 'mock/index.html'): passa il percorso al posto dell'URL; CSS, script e immagini relativi funzionano."
    ),
    group="web",
    annunci=[
        "Apro la pagina…",
        "Apro il sito…",
        "Carico la pagina…",
        "Apro il browser…",
        "Visito la pagina…",
    ],
    avanzamento="Apro il browser…",
)
async def naviga_apri(
    url: str, screenshot: bool = False, id_conversazione: IdConversazione = None, ctx: Context | None = None
) -> list:
    _browser_disponibile()
    url = await asyncio.to_thread(url_o_file, url, cartella_lavoro(id_conversazione))
    chiave = _chiave(id_conversazione)
    s = await _sessione(chiave, crearla=True)

    async def apri(page: "Page") -> None:
        host = urlparse(url).hostname or ""
        avanza("Apro un file della conversazione" if e_url_workspace(url) else f"Apro la pagina su {host}")
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=25000)
        if resp is not None and resp.status >= 400:
            raise UserError(f"La pagina ha risposto con HTTP {resp.status}: {page.url}")
        await accetta_cookie(page)

    return await _esegui(s, apri, screenshot=screenshot, base=cartella_lavoro(id_conversazione))


@tool(
    "naviga_azione",
    title="Azione sul browser",
    description=(
        "Esegue un'azione sulla pagina della sessione di navigazione aperta con naviga_apri e restituisce lo stato "
        "dopo l'azione. Azioni: 'clicca' (selettore CSS o testo del link/bottone), 'scrivi' (testo in un campo: "
        "selettore CSS o nome, etichetta o segnaposto del campo), 'premi' (tasto di tastiera in 'valore', es. "
        "'Enter'), 'indietro', 'avanti', 'aggiorna', 'scorri_giu', 'scorri_su', 'stato' (URL, testo ed elementi "
        "della pagina senza muoversi; con screenshot=true allega uno screenshot), 'chiudi' (chiude la sessione "
        "con cookie e login; si chiude comunque da sola dopo qualche minuto di inattività). Richiede una pagina "
        "aperta: se non c'è, usa prima naviga_apri. Inviare un modulo o dati scritti a un sito "
        "richiede SEMPRE la conferma "
        "dell'utente: in quel caso l'azione restituisce la domanda di conferma e, dopo il sì, va richiamata con il "
        "codice_conferma ricevuto."
    ),
    group="web",
    annunci=[
        "Navigo…",
        "Controllo la pagina…",
        "Interagisco con la pagina…",
        "Procedo con la navigazione…",
        "Agisco sulla pagina…",
    ],
    avanzamento="Agisco sulla pagina…",
)
async def naviga_azione(
    azione: str = "",
    selettore: str = "",
    testo: str = "",
    valore: str = "",
    screenshot: bool = False,
    codice_conferma: str = "",
    id_conversazione: IdConversazione = None,
    ctx: Context | None = None,
) -> list | str:
    if (azione or "").strip().lower() == "chiudi" and not codice_conferma.strip():
        return await _naviga_chiudi(id_conversazione)
    _browser_disponibile()
    if (azione or "").strip().lower() == "stato" and not codice_conferma.strip():
        return await _naviga_stato(screenshot, id_conversazione)
    chiave = _chiave(id_conversazione)
    if codice_conferma.strip():
        dati = prendi_attesa(codice_conferma, "naviga_invio", id_conversazione)
        if dati["chiave"] != chiave:
            raise UserError("Il codice di conferma appartiene a un'altra conversazione: invio annullato.")
        s = await _sessione(dati["chiave"])
        if s is None or s.page.url != dati["url"]:
            raise UserError("La pagina è cambiata dopo la richiesta di conferma: invio annullato. Ripeti l'azione.")
        return await _esegui_confermato(s, dati)

    azione = (azione or "").strip().lower()
    selettore, testo, valore = selettore.strip(), testo.strip(), valore.strip()
    if azione not in _AZIONI:
        validi = ", ".join([*_AZIONI, "stato", "chiudi"])
        raise UserError(f"Azione '{azione}' non riconosciuta. Azioni valide: {validi}.")
    if azione == "clicca" and not selettore and not testo:
        raise UserError("Per 'clicca' indica un selettore CSS o il testo del link/bottone.")
    if azione == "scrivi" and not valore:
        raise UserError("Per 'scrivi' indica il testo da inserire in 'valore'.")
    if azione == "scrivi" and not selettore and not testo:
        raise UserError("Per 'scrivi' indica un selettore CSS (es. 'input[name=\"q\"]') o il nome del campo.")
    if azione == "premi" and not valore:
        raise UserError("Per 'premi' indica il tasto in 'valore' (es. 'Enter', 'Tab', 'Escape').")
    s = await _sessione(chiave)
    if s is None:
        raise UserError("Nessuna pagina aperta in questa sessione: usa prima naviga_apri con un URL.")

    dati_azione = {"azione": azione, "selettore": selettore, "testo": testo, "valore": valore}
    url_prima = s.page.url
    invio = await _invio_previsto(s, azione, selettore, testo, valore)
    if invio:
        return await _chiedi_invio(ctx, s, chiave, dati_azione, url_prima, invio, id_conversazione)
    risultato = await _esegui(s, _crea_azione(azione, selettore, testo, valore, s))
    if s.bloccata is not None:  # la pagina ha provato a spedire dati scritti dall'agente
        bloccata, s.bloccata = s.bloccata, None
        return await _chiedi_invio(
            ctx, s, chiave, dati_azione, url_prima, {"indirizzo": bloccata["url"]}, id_conversazione
        )
    return risultato


async def _naviga_stato(screenshot: bool, id_conversazione: str | None) -> list:
    _browser_disponibile()
    s = await _sessione(_chiave(id_conversazione))
    if s is None:
        return [TextContent(type="text", text="Nessuna pagina aperta in questa sessione di navigazione.")]
    async with s.lock:
        s.tocca()
        return await _stato(s.page, screenshot, cartella_lavoro(id_conversazione))


async def _naviga_chiudi(id_conversazione: str | None) -> str:
    chiave = _chiave(id_conversazione)
    async with _CREAZIONE:
        s = _SESSIONI.pop(chiave, None)
    if s is None:
        return "Nessuna pagina aperta in questa sessione di navigazione."
    async with s.lock:
        await s.chiudi()
    return "Sessione di navigazione chiusa."
