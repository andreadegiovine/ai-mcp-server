"""Strumenti: navigazione interattiva con una sessione browser persistente (navigare come un utente reale)."""

import asyncio
import contextlib
import time
from typing import Any

from mcp.types import TextContent

from nucleo.browser import BROWSER, PLAYWRIGHT_DISPONIBILE, accetta_cookie
from nucleo.configurazione import env_int, logger
from nucleo.rete import controlla_url, immagine_a_contenuto
from nucleo.server import UserError, tool
from nucleo.utilita import now
from nucleo.workspace import IdConversazione, cartella_lavoro, relativo

try:
    from playwright.async_api import Page
    from playwright.async_api import TimeoutError as PlaywrightTimeout
except ImportError:  # pragma: no cover
    Page = Any  # type: ignore[misc,assignment]
    PlaywrightTimeout = TimeoutError  # type: ignore[misc,assignment]

NAVIGA_TIMEOUT_INATTIVITA = env_int("NAVIGA_TIMEOUT_INATTIVITA", 10)  # minuti
NAVIGA_MAX_PAGINE = env_int("NAVIGA_MAX_PAGINE", 5)  # pagine persistenti totali (tutte le conversazioni)
NAVIGA_TESTO_CHARS = env_int("NAVIGA_TESTO_CHARS", 4000)
NAVIGA_ELEMENTI_MAX = 40
_LARGHEZZA = 1366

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


class _Sessione:
    """Una pagina aperta e mantenuta viva tra le chiamate, con il suo lock e l'ultima attività."""

    def __init__(self, page: "Page"):
        self.page = page
        self.lock = asyncio.Lock()
        self.ultima_attivita = time.monotonic()

    def tocca(self) -> None:
        self.ultima_attivita = time.monotonic()

    @property
    def viva(self) -> bool:
        try:
            return not self.page.is_closed()
        except Exception:
            return False


_SESSIONI: dict[str, "_Sessione"] = {}  # chiave: cartella di lavoro della conversazione (o workspace globale)


def _chiave(id_conversazione: str | None) -> str:
    return str(cartella_lavoro(id_conversazione))


async def _crea_pagina(chiave: str) -> "_Sessione":
    """Apre una nuova pagina nel contesto browser condiviso, rispettando il numero massimo di pagine persistenti."""
    ctx = await BROWSER.contesto()
    for k, s in sorted(_SESSIONI.items(), key=lambda x: x[1].ultima_attivita):
        if len(_SESSIONI) < NAVIGA_MAX_PAGINE:
            break
        if k != chiave:
            logger.info(f"naviga: limite di {NAVIGA_MAX_PAGINE} pagine raggiunto, chiudo la sessione più vecchia ({k})")
            with contextlib.suppress(Exception):
                await s.page.close()
            del _SESSIONI[k]
    page = await ctx.new_page()

    async def _blocca(route):
        # come BROWSER.pagina(): niente media/font per risparmiare banda
        if route.request.resource_type in ("media", "font"):
            await route.abort()
        else:
            await route.fallback()

    await page.route("**/*", _blocca)
    sessione = _Sessione(page)
    _SESSIONI[chiave] = sessione
    return sessione


async def _sessione_attiva(chiave: str, crearla: bool = False) -> "_Sessione | None":
    """Restituisce la sessione, chiudendola se inattiva da troppo; se 'crearla' e assente, la apre."""
    s = _SESSIONI.get(chiave)
    if s is not None and not s.viva:
        del _SESSIONI[chiave]
        s = None
    if s is not None and time.monotonic() - s.ultima_attivita > NAVIGA_TIMEOUT_INATTIVITA * 60:
        logger.info(f"naviga: sessione {chiave} inattiva da troppo tempo, la chiudo")
        with contextlib.suppress(Exception):
            await s.page.close()
        del _SESSIONI[chiave]
        s = None
    if s is None and crearla:
        s = await _crea_pagina(chiave)
    return s


async def _aspetta_caricamento(page: "Page") -> None:
    with contextlib.suppress(Exception):
        await page.wait_for_load_state("domcontentloaded", timeout=5000)
    with contextlib.suppress(Exception):
        await page.wait_for_load_state("networkidle", timeout=6000)


async def _stato(page: "Page", screenshot: bool = False, base=None) -> list:
    """Testo della pagina, intestazione (titolo e URL) ed elenco degli elementi interattivi; opzionale screenshot."""
    stato = await page.evaluate(_JS_STATO, NAVIGA_ELEMENTI_MAX)
    testo = (stato.get("testo") or "").strip()
    troncato = len(testo) > NAVIGA_TESTO_CHARS
    titolo = await page.title()
    parti = [
        f"URL: {page.url}",
        f"Titolo: {titolo}",
        f"\n{testo[:NAVIGA_TESTO_CHARS]}",
    ]
    if troncato:
        parti[-1] += f"\n\n[Testo troncato a {NAVIGA_TESTO_CHARS} caratteri su {len(testo)}]"
    elementi = stato.get("elementi") or []
    if elementi:
        parti.append(f"Elementi interattivi visibili ({len(elementi)}):\n- " + "\n- ".join(elementi))
    risultato = [TextContent(type="text", text="\n".join(parti))]
    if screenshot:
        if base is None:
            raise UserError("Per lo screenshot serve id_conversazione, così so dove salvarlo nel workspace.")
        png = await page.screenshot()
        cartella = base / "screenshot"
        cartella.mkdir(parents=True, exist_ok=True)
        nome = cartella / f"naviga_{now():%Y%m%d_%H%M%S}.png"
        nome.write_bytes(png)
        img = immagine_a_contenuto(png, _LARGHEZZA)
        risultato.append(img)
        risultato.insert(0, TextContent(type="text", text=f"Screenshot salvato in {relativo(nome, base)}."))
    return risultato


async def _esegui(chiave: str, azione) -> list:
    """Esegue un'azione sulla sessione (creandola se serve) sotto lock e restituisce lo stato successivo."""
    async with (await _sessione_attiva(chiave, crearla=True)).lock:
        s = _SESSIONI[chiave]
        s.tocca()
        try:
            await azione(s.page)
        except PlaywrightTimeout as e:
            dove = s.page.url if s.viva else "(pagina chiusa)"
            raise UserError(f"Timeout durante l'azione ({e}). La pagina è rimasta su {dove}.")
        except Exception as e:
            raise UserError(f"Azione non riuscita: {type(e).__name__}: {e}")
        # la navigazione innescata dall'azione (es. Invio in un form) parte in modo asincrono:
        # una breve attesa evita di leggere il documento vecchio
        await s.page.wait_for_timeout(250)
        for tentativo in range(3):
            await _aspetta_caricamento(s.page)
            try:
                return await _stato(s.page)
            except Exception:
                if tentativo == 2:
                    raise
                await s.page.wait_for_timeout(500)


def _browser_disponibile() -> None:
    if not PLAYWRIGHT_DISPONIBILE:
        raise UserError("Playwright non disponibile: il browser del server non può navigare.")


@tool(
    "naviga_apri",
    title="Apri il browser",
    description=(
        "Apre un URL nella sessione di browser persistente dell'agente e ne restituisce testo, titolo ed elementi "
        "interattivi, SENZA chiudere la pagina: la sessione resta viva tra le chiamate (cookie inclusi), così puoi "
        "navigare come un utente con naviga_azione (clicca, scrivi, indietro...). Diverso da leggi_pagina_web, che "
        "estrae il testo e chiude. La sessione si chiude da sola dopo qualche minuto di inattività o con "
        "naviga_chiudi. Facoltativo: id_conversazione per isolare le conversazioni."
    ),
    group="web",
    annunci=[
        "Apro la pagina…",
        "Apro il sito…",
        "Carico la pagina…",
        "Apro il browser…",
        "Visito la pagina…",
    ],
)
async def naviga_apri(url: str, screenshot: bool = False, id_conversazione: IdConversazione = None) -> list:
    _browser_disponibile()
    url = await asyncio.to_thread(controlla_url, url)
    chiave = _chiave(id_conversazione)
    base = cartella_lavoro(id_conversazione)

    async def apri(page: "Page") -> list:
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=25000)
        if resp is not None and resp.status >= 400:
            raise UserError(f"La pagina ha risposto con HTTP {resp.status}: {page.url}")
        await accetta_cookie(page)
        return await _stato(page, screenshot, base)

    return await _esegui(chiave, apri)


@tool(
    "naviga_azione",
    title="Azione sul browser",
    description=(
        "Esegue un'azione sulla pagina della sessione di navigazione aperta con naviga_apri e restituisce lo stato "
        "dopo l'azione. Azioni: 'clicca' (selettore CSS o testo del link/bottone), 'scrivi' (testo in un campo: "
        "selettore CSS o nome del campo), 'premi' (tasto di tastiera in 'valore', es. 'Enter'), 'indietro', "
        "'avanti', 'aggiorna', 'scorri_giu', 'scorri_su'. Richiede una pagina aperta: se non c'è, usa prima "
        "naviga_apri."
    ),
    group="web",
    annunci=[
        "Navigo…",
        "Eseguo l'azione…",
        "Interagisco con la pagina…",
        "Procedo con la navigazione…",
        "Agisco sulla pagina…",
    ],
)
async def naviga_azione(
    azione: str,
    selettore: str = "",
    testo: str = "",
    valore: str = "",
    id_conversazione: IdConversazione = None,
) -> list:
    _browser_disponibile()
    chiave = _chiave(id_conversazione)
    azione = (azione or "").strip().lower()
    selettore, testo, valore = selettore.strip(), testo.strip(), valore.strip()
    if azione not in ("clicca", "scrivi", "premi", "indietro", "avanti", "aggiorna", "scorri_giu", "scorri_su"):
        raise UserError(
            f"Azione '{azione}' non riconosciuta. Azioni valide: clicca, scrivi, premi, indietro, avanti, "
            "aggiorna, scorri_giu, scorri_su."
        )
    if await _sessione_attiva(chiave) is None:
        raise UserError("Nessuna pagina aperta in questa sessione: usa prima naviga_apri con un URL.")

    coroutine = None

    if azione in ("indietro", "avanti", "aggiorna", "scorri_giu", "scorri_su"):

        async def semplice(page: "Page") -> list:
            if azione == "indietro":
                await page.go_back(wait_until="domcontentloaded", timeout=25000)
            elif azione == "avanti":
                await page.go_forward(wait_until="domcontentloaded", timeout=25000)
            elif azione == "aggiorna":
                await page.reload(wait_until="domcontentloaded", timeout=25000)
            else:
                await page.mouse.wheel(0, 800 if azione == "scorri_giu" else -800)
                await page.wait_for_timeout(300)
            return await _stato(page)

        coroutine = semplice

    elif azione == "clicca":
        if not selettore and not testo:
            raise UserError("Per 'clicca' indica un selettore CSS o il testo del link/bottone.")

        async def clicca(page: "Page") -> list:
            candidati = [selettore] if selettore else []
            if testo:
                candidati.append(f"text={testo}")
            for candidato in candidati:
                loc = page.locator(candidato).first
                try:
                    if await loc.is_visible(timeout=2000):
                        await loc.click(timeout=8000)
                        return await _stato(page)
                except Exception:
                    continue
            visibili = await page.evaluate(
                """() => [...document.querySelectorAll('a, button')].filter(e => {
                    const r = e.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                }).slice(0, 15).map(e => e.innerText.trim().slice(0, 60)).filter(Boolean)"""
            )
            dettaglio = "; " + ", ".join(visibili) if visibili else ""
            raise UserError(
                f"Non trovo un elemento cliccabile per '{selettore or testo}'{dettaglio}. "
                "Controlla lo stato della pagina e riprova con il selettore o il testo giusto."
            )

        coroutine = clicca

    elif azione == "scrivi":
        if not valore:
            raise UserError("Per 'scrivi' indica il testo da inserire in 'valore'.")
        if not selettore and not testo:
            raise UserError("Per 'scrivi' indica un selettore CSS (es. 'input[name=\"q\"]') o il nome del campo.")

        async def scrivi(page: "Page") -> list:
            candidati = [selettore] if selettore else []
            if testo:
                candidati.append(f"[placeholder*='{testo}' i]")
            for candidato in candidati:
                loc = page.locator(candidato).first
                try:
                    if await loc.is_visible(timeout=1500):
                        await loc.fill(valore, timeout=5000)
                        return await _stato(page)
                except Exception:
                    continue
            campi = await page.evaluate(
                """() => [...document.querySelectorAll('input, textarea, select')].filter(e => {
                    const r = e.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                }).slice(0, 10).map(e => e.name || e.placeholder || e.type)"""
            )
            dettaglio = "; campi presenti: " + ", ".join(campi) if campi else ""
            raise UserError(f"Non trovo il campo '{selettore or testo}'.{dettaglio}")

        coroutine = scrivi

    else:  # premi
        if not valore:
            raise UserError("Per 'premi' indica il tasto in 'valore' (es. 'Enter', 'Tab', 'Escape').")
        tasto = valore

        async def premi(page: "Page") -> list:
            await page.keyboard.press(tasto)

        coroutine = premi

    return await _esegui(chiave, coroutine)


@tool(
    "naviga_stato",
    title="Stato del browser",
    description=(
        "Restituisce URL, titolo, testo ed elementi interattivi della pagina aperta nella sessione di navigazione, "
        "senza muoversi. Con screenshot=True allega anche uno screenshot (serve id_conversazione). "
        "Se non c'è nessuna pagina aperta lo dice."
    ),
    group="web",
    annunci=[
        "Controllo dov'è il browser…",
        "Vedo la pagina aperta…",
        "Guardo a che punto siamo…",
        "Verifico la navigazione…",
        "Controllo lo stato della sessione…",
    ],
)
async def naviga_stato(screenshot: bool = False, id_conversazione: IdConversazione = None) -> list:
    _browser_disponibile()
    chiave = _chiave(id_conversazione)
    s = await _sessione_attiva(chiave)
    if s is None:
        return [TextContent(type="text", text="Nessuna pagina aperta in questa sessione di navigazione.")]
    async with s.lock:
        s.tocca()
        return await _stato(s.page, screenshot, cartella_lavoro(id_conversazione))


@tool(
    "naviga_chiudi",
    title="Chiudi il browser",
    description=(
        "Chiude la pagina aperta nella sessione di navigazione (i cookie restano nella sessione browser del server). "
        "La sessione si chiude comunque da sola dopo qualche minuto di inattività."
    ),
    group="web",
    annunci=[
        "Chiudo la pagina…",
        "Chiudo il browser…",
        "Concludo la navigazione…",
        "Chiudo la sessione…",
        "Libero la pagina…",
    ],
)
async def naviga_chiudi(id_conversazione: IdConversazione = None) -> str:
    chiave = _chiave(id_conversazione)
    s = _SESSIONI.pop(chiave, None)
    if s is None:
        return "Nessuna pagina aperta in questa sessione di navigazione."
    async with s.lock:
        with contextlib.suppress(Exception):
            await s.page.close()
    return "Pagina di navigazione chiusa."
