"""Test end-to-end: area navigazione."""

import re

from comune import (
    DATA,
    W,
    asyncio,
    check,
    mocks,
    sezione,
)

import nucleo.browser as n_browser
import nucleo.configurazione as n_cfg
import tools.navigazione_web as t_nav


async def esegui(k):
    # --- Navigazione interattiva (naviga_*): sessione persistente per conversazione ---
    sezione("navigazione")
    from mcp.types import ImageContent

    def tn(res):
        return res if isinstance(res, str) else "\n".join(getattr(c, "text", "") for c in res)

    N = W + "/nav"
    conv = "naviga-test"
    t = tn(await t_nav.naviga_azione(azione="stato", id_conversazione=conv))
    check("stato senza pagina aperta", "Nessuna pagina aperta" in t, t)
    t = tn(await t_nav.naviga_azione(azione="indietro", id_conversazione=conv))
    check("azione senza pagina aperta", "Nessuna pagina aperta" in t, t)
    r = await t_nav.naviga_apri(url=N + "/", screenshot=True, id_conversazione=conv)
    t = tn(r)
    check("apri: URL, titolo e testo", "Titolo: Home" in t and "Benvenuto" in t, t)
    check("apri con screenshot: immagine restituita", any(isinstance(c, ImageContent) for c in r), [type(c) for c in r])
    t = tn(await t_nav.naviga_apri(url="ftp://esempio.com/file", id_conversazione=conv))
    check("apri: schema non http/https rifiutato", "rifiutato" in t.lower(), t)
    t = tn(await t_nav.naviga_apri(url="http://192.168.1.1/", id_conversazione=conv))
    check("apri: rete locale rifiutata", "rifiutato" in t.lower() or "non consentit" in t.lower(), t)
    t = tn(await t_nav.naviga_azione(azione="clicca", testo="Vai a pagina 2", id_conversazione=conv))
    check("clicca per testo: pagina 2", "/nav/pagina2" in t and "Sezione due" in t, t)
    t = tn(await t_nav.naviga_azione(azione="indietro", id_conversazione=conv))
    check("indietro", "Titolo: Home" in t, t)
    t = tn(await t_nav.naviga_azione(azione="avanti", id_conversazione=conv))
    check("avanti", "Sezione due" in t, t)
    await t_nav.naviga_azione(azione="indietro", id_conversazione=conv)
    await t_nav.naviga_azione(azione="scrivi", selettore='input[name="q"]', valore="ravioli", id_conversazione=conv)
    t = tn(await t_nav.naviga_azione(azione="clicca", testo="Cerca", id_conversazione=conv))
    check("ricerca (modulo GET) senza conferma", "Risultati per: ravioli" in t, t)
    await t_nav.naviga_azione(azione="indietro", id_conversazione=conv)
    t = tn(await t_nav.naviga_azione(azione="scrivi", testo="cerca", valore="pizza", id_conversazione=conv))
    check("scrivi per segnaposto", "Non trovo il campo" not in t, t)
    t = tn(await t_nav.naviga_azione(azione="premi", valore="Enter", id_conversazione=conv))
    check("Invio su modulo GET senza conferma", "Risultati per: pizza" in t, t)
    t = tn(await t_nav.naviga_azione(azione="clicca", testo="Elemento magico", id_conversazione=conv))
    check("click su elemento assente: errore con candidati", "Non trovo un elemento" in t, t)
    t = tn(await t_nav.naviga_azione(azione="salta", id_conversazione=conv))
    check("azione sconosciuta", "non riconosciuta" in t, t)
    t = tn(await t_nav.naviga_apri(url=N + "/inesistente", id_conversazione=conv))
    check("HTTP 404: messaggio pulito", t.startswith("La pagina ha risposto con HTTP 404") and "UserError" not in t, t)

    # modulo in POST: conferma obbligatoria, poi invio
    await t_nav.naviga_apri(url=N + "/login", id_conversazione=conv)
    t = tn(await t_nav.naviga_azione(azione="scrivi", testo="Nome dell'utente", valore="mario", id_conversazione=conv))
    check("scrivi per etichetta con apostrofo", "Non trovo il campo" not in t, t)
    await t_nav.naviga_azione(azione="scrivi", testo="password", valore="segreta99", id_conversazione=conv)
    t = tn(await t_nav.naviga_azione(azione="clicca", testo="Accedi", id_conversazione=conv))
    m_conf = re.search(r"codice_conferma='([A-F0-9]+)'", t)
    check(
        "modulo POST: conferma richiesta, password nascosta, niente inviato",
        m_conf and "utente: mario" in t and "segreta99" not in t and not mocks.NAV_RICEVUTI,
        (t, mocks.NAV_RICEVUTI),
    )
    t = tn(await t_nav.naviga_azione(codice_conferma=m_conf.group(1) if m_conf else "x", id_conversazione=conv))
    check(
        "modulo POST inviato dopo la conferma",
        "Accesso eseguito" in t and any(p == "/nav/accedi" and "utente=mario" in c for p, c in mocks.NAV_RICEVUTI),
        (t, mocks.NAV_RICEVUTI),
    )
    t = tn(await t_nav.naviga_azione(codice_conferma=m_conf.group(1) if m_conf else "x", id_conversazione=conv))
    check("codice di conferma usabile una volta sola", "non valido" in t, t)

    # invio con fetch (pagina "moderna"): fermato finché l'utente non conferma; la telemetria passa
    mocks.NAV_RICEVUTI.clear()
    await t_nav.naviga_apri(url=N + "/app", id_conversazione=conv)
    check(
        "richieste senza dati scritti dall'agente non fermate",
        any(p == "/nav/telemetria" for p, _ in mocks.NAV_RICEVUTI),
    )
    await t_nav.naviga_azione(azione="scrivi", testo="messaggio", valore="ciao dal test", id_conversazione=conv)
    t = tn(await t_nav.naviga_azione(azione="clicca", testo="Manda", id_conversazione=conv))
    m_conf = re.search(r"codice_conferma='([A-F0-9]+)'", t)
    check(
        "fetch con i dati scritti: fermato e conferma richiesta",
        m_conf and not any(p == "/nav/api" for p, _ in mocks.NAV_RICEVUTI),
        (t, mocks.NAV_RICEVUTI),
    )
    t = tn(await t_nav.naviga_azione(codice_conferma=m_conf.group(1) if m_conf else "x", id_conversazione=conv))
    check(
        "fetch inviato dopo la conferma",
        "inviato 200" in t and any(p == "/nav/api" and "ciao dal test" in c for p, c in mocks.NAV_RICEVUTI),
        (t, mocks.NAV_RICEVUTI),
    )

    # link e moduli che aprono una nuova scheda
    await t_nav.naviga_apri(url=N + "/schede", id_conversazione=conv)
    t = tn(await t_nav.naviga_azione(azione="clicca", testo="Nuova scheda", id_conversazione=conv))
    check("link in una nuova scheda: si continua lì", "Titolo: Pagina 2" in t, t)
    t = tn(await t_nav.naviga_azione(azione="clicca", testo="Torna a home", id_conversazione=conv))
    t2 = tn(await t_nav.naviga_azione(azione="indietro", id_conversazione=conv))
    t3 = tn(await t_nav.naviga_azione(azione="indietro", id_conversazione=conv))
    check(
        "nuova scheda: indietro fino alla pagina di partenza",
        "Titolo: Home" in t and "Titolo: Pagina 2" in t2 and "Titolo: Schede" in t3,
        (t, t2, t3),
    )
    t = tn(await t_nav.naviga_azione(azione="clicca", testo="Scheda lenta", id_conversazione=conv))
    check("nuova scheda lenta ad aprirsi: attesa", "Arrivata tardi" in t, t)
    await t_nav.naviga_azione(azione="indietro", id_conversazione=conv)
    t = tn(await t_nav.naviga_azione(azione="clicca", testo="Finestra", id_conversazione=conv))
    check("finestra aperta dalla pagina", "Titolo: Pagina 2" in t, t)
    await t_nav.naviga_azione(azione="indietro", id_conversazione=conv)
    mocks.NAV_RICEVUTI.clear()
    await t_nav.naviga_azione(azione="scrivi", testo="nome", valore="mario", id_conversazione=conv)
    s_nav = t_nav._SESSIONI[t_nav._chiave(conv)]
    await t_nav._esegui(
        s_nav, lambda p: p.evaluate("document.forms[0].submit()")
    )  # aggira il controllo prima del click
    check(
        "modulo che si apre in una nuova scheda: i dati non partono senza conferma",
        s_nav.bloccata and not mocks.NAV_RICEVUTI and s_nav.page.url.endswith("/schede"),
        (s_nav.bloccata, mocks.NAV_RICEVUTI, s_nav.page.url),
    )
    t = tn(await t_nav.naviga_azione(azione="clicca", testo="Spedisci", id_conversazione=conv))
    m_conf = re.search(r"codice_conferma='([A-F0-9]+)'", t)
    t = tn(await t_nav.naviga_azione(codice_conferma=m_conf.group(1) if m_conf else "x", id_conversazione=conv))
    check("modulo in una nuova scheda: inviato dopo la conferma", "Accesso eseguito" in t, t)

    # cookie separati per conversazione e mai salvati su disco
    await t_nav.naviga_apri(url=N + "/cookie", id_conversazione=conv)
    t = tn(await t_nav.naviga_apri(url=N + "/chi", id_conversazione=conv))
    check("cookie mantenuto nella stessa conversazione", "UTENTE-A" in t, t)
    t = tn(await t_nav.naviga_apri(url=N + "/chi", id_conversazione="naviga-altra"))
    check("cookie non visibile in un'altra conversazione", "cookie: nessuno" in t, t)
    await t_nav.naviga_azione(azione="chiudi", id_conversazione="naviga-altra")

    # due aperture insieme nella stessa conversazione: una sola pagina
    await t_nav.naviga_azione(azione="chiudi", id_conversazione=conv)
    await asyncio.gather(
        t_nav.naviga_apri(url=N + "/", id_conversazione=conv), t_nav.naviga_apri(url=N + "/", id_conversazione=conv)
    )
    sess = t_nav._SESSIONI.get(t_nav._chiave(conv))
    check("aperture concorrenti: una sola pagina", sess is not None and len(sess.contesto.pages) == 1)
    t1 = tn(await t_nav.naviga_azione(azione="stato", id_conversazione=conv))
    t2 = tn(await t_nav.naviga_azione(azione="stato", id_conversazione=conv))
    check("sessione persistente tra le chiamate", "Titolo: Home" in t1 and t1 == t2, (t1, t2))
    t = tn(await t_nav.naviga_azione(azione="stato", screenshot=True, id_conversazione=conv))
    foto = list((n_cfg.WORKSPACE_DIR / conv / "screenshot").glob("naviga_*.png"))
    check("screenshot nella cartella della conversazione", bool(foto), foto)
    t = tn(await t_nav.naviga_azione(azione="chiudi", id_conversazione=conv))
    check("chiudi", "chiusa" in t, t)
    t = tn(await t_nav.naviga_azione(azione="stato", id_conversazione=conv))
    check("dopo chiudi: nessuna pagina", "Nessuna pagina aperta" in t, t)

    # limite di sessioni e chiusura automatica delle inattive (senza nuove chiamate)
    originali = t_nav.NAVIGA_MAX_PAGINE, t_nav.NAVIGA_TIMEOUT_INATTIVITA, t_nav.INTERVALLO_PULIZIA
    try:
        t_nav.NAVIGA_MAX_PAGINE = 1
        await t_nav.naviga_apri(url=N + "/", id_conversazione="naviga-a")
        await t_nav.naviga_apri(url=N + "/", id_conversazione="naviga-b")
        t = tn(await t_nav.naviga_azione(azione="stato", id_conversazione="naviga-a"))
        check("limite sessioni: la più vecchia viene chiusa", "Nessuna pagina aperta" in t, t)
        t_nav.NAVIGA_TIMEOUT_INATTIVITA, t_nav.INTERVALLO_PULIZIA = 0.01, 0.2
        await t_nav.chiudi_tutte()
        await t_nav.naviga_apri(url=N + "/", id_conversazione="naviga-b")
        await asyncio.sleep(2)
        check("sessioni inattive chiuse da sole", not t_nav._SESSIONI, list(t_nav._SESSIONI))
    finally:
        t_nav.NAVIGA_MAX_PAGINE, t_nav.NAVIGA_TIMEOUT_INATTIVITA, t_nav.INTERVALLO_PULIZIA = originali
        await t_nav.chiudi_tutte()
    stato_browser = DATA / "browser_state.json"
    await n_browser.BROWSER.chiudi()
    check(
        "cookie della navigazione non salvati su disco",
        not stato_browser.exists() or "UTENTE-A" not in stato_browser.read_text(),
    )
