"""Test end-to-end: area web."""

from comune import (
    W,
    check,
    sezione,
    t_ricerca,
    testo,
)

import nucleo.browser as n_browser
import nucleo.server as n_server
import tools.immagini as t_img


async def esegui(k):
    call = k.call
    # --- web ---
    sezione("web")
    t = testo(await call("leggi_pagina_web", url=W + "/articolo"))
    check(
        "leggi pagina (browser+trafilatura)",
        "Guida alla pasta" in t and "Parte 1 di" in t and "Menu Home" not in t and "pasta.png" in t,
        t[:600],
    )
    t2 = testo(await call("leggi_pagina_web", url=W + "/articolo", parte=2))
    check("leggi pagina parte 2", "[Parte 2 di" in t2, t2[:200])
    t = testo(await call("leggi_pagina_web", url=W + "/doc.pdf"))
    check("leggi PDF", "4200 kWh" in t, t)
    t = testo(await call("leggi_pagina_web", url="file:///etc/passwd"))
    check("blocca file:// senza conversazione", "id_conversazione" in t and "root:" not in t, t)
    t = testo(await call("leggi_pagina_web", url="http://192.168.178.48:8123/"))
    check("blocca IP privato (SSRF)", "rete locale" in t, t)
    t = testo(await call("leggi_pagina_web", url="http://localhost:18123/api/states"))
    check("blocca localhost", "rete locale" in t, t)
    t = testo(await call("scarica_file", url=W + "/redirect-locale"))
    check("blocca redirect verso rete interna", "rifiutato" in t, t)
    r = await call("vedi_immagine", sorgente=W + "/img/pasta.png")
    check(
        "vedi_immagine restituisce immagine",
        any(c.type == "image" for c in r.content) and "![immagine]" in testo(r),
        testo(r),
    )
    r = await call("screenshot_pagina", url=W + "/articolo")
    check(
        "screenshot restituisce immagine",
        any(c.type == "image" and c.mimeType == "image/jpeg" for c in r.content),
        testo(r),
    )
    t = testo(await call("scarica_file", url=W + "/file.bin", percorso_destinazione="dl/file.bin"))
    check("scarica_file", "dl/file.bin" in t and "1.0 KB" in t, t)
    t = testo(await call("scarica_file", url=W + "/file.bin", percorso_destinazione="../../fuori.bin"))
    check("scarica_file fuori workspace bloccato", "fuori dal workspace" in t, t)

    # immagini: motori esterni non raggiungibili qui -> sostituisco la sorgente DDG con dati locali
    t_img._immagini_ddg = lambda q, n: [
        {
            "immagine": W + "/img/pasta.png",
            "anteprima": W + "/img/pasta.png",
            "titolo": "Pasta [1]",
            "pagina": W + "/articolo",
        },
        {"immagine": "http://10.0.0.5/x.png", "anteprima": "", "titolo": "interna", "pagina": ""},
        {
            "immagine": W + "/non-esiste.png",
            "anteprima": W + "/non-esiste.png",
            "titolo": "rotta",
            "pagina": "",
        },
    ]
    r = await call("cerca_online", query="pasta", tipo="immagini", num_risultati=3)
    t = testo(r)
    check(
        "cerca_immagini: anteprime + markdown, scarta interne/rotte",
        sum(c.type == "image" for c in r.content) == 1
        and "![Pasta (1)](" in t
        and "interna" not in t
        and "rotta" not in t,
        t,
    )

    # ricerca web: simulo fallimento Google/DDG -> verifica il ripiego
    async def g_fail(q):
        raise RuntimeError("captcha")

    t_ricerca._cerca_google = g_fail
    t_ricerca._cerca_ddg = lambda q, n: [
        {"url": "https://www.google.com/aclk?ad=1", "titolo": "Annuncio", "snippet": ""},
        {"url": "https://example.org/a", "titolo": "Risultato A", "snippet": "desc A"},
        {"url": "https://example.org/a#x", "titolo": "Dup", "snippet": ""},
    ]
    t = testo(await call("cerca_online", query="prova"))
    check(
        "cerca_online fallback DDG + filtro annunci/duplicati",
        "DuckDuckGo" in t and "Risultato A" in t and "Annuncio" not in t and "Dup" not in t,
        t,
    )
    # dopo un captcha Google si salta per un po'
    prove = []

    async def g_captcha(q):
        prove.append(q)
        raise t_ricerca.GoogleBlocca("Google ha mostrato un captcha")

    t_ricerca._cerca_google = g_captcha
    t_ricerca._google.update(errori=0, riprova_dal=0.0)
    await call("cerca_online", query="uno")
    t = testo(await call("cerca_online", query="due"))
    check("cerca_online: dopo il captcha non riprova Google ogni volta", prove == ["uno"] and "Risultato A" in t, prove)
    t_ricerca._google["riprova_dal"] = 0.0
    await call("cerca_online", query="tre")
    check("cerca_online: Google riprovato dopo la pausa", prove == ["uno", "tre"], prove)
    t_ricerca._google.update(errori=0, riprova_dal=0.0)
    check(
        "decodifica redirect Bing",
        t_ricerca._pulisci_url_risultato(
            "https://www.bing.com/ck/a?!&&p=x&u=a1aHR0cHM6Ly9leGFtcGxlLmNvbS9wYWdpbmE&ntb=1"
        )
        == "https://example.com/pagina",
    )
    check(
        "decodifica redirect Google",
        t_ricerca._pulisci_url_risultato("https://www.google.it/url?q=https://ex.com/p&sa=U") == "https://ex.com/p",
    )

    # browser mancante (es. Playwright aggiornato senza 'playwright install') -> messaggio chiaro
    percorso_ok = n_browser.CHROMIUM_PATH
    n_browser.CHROMIUM_PATH = "/opt/non-esiste/chrome"
    try:
        await n_browser.BrowserManager().contesto()
        errore = ""
    except n_server.UserError as e:
        errore = str(e)
    n_browser.CHROMIUM_PATH = percorso_ok
    check(
        "browser mancante: messaggio con il comando per installarlo",
        "playwright install chromium" in errore,
        errore,
    )
