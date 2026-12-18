"""Test end-to-end: area browser_locale (file della conversazione aperti nel browser dell'agente)."""

from comune import check, sezione, testo

import nucleo.configurazione as n_cfg


async def esegui(k):
    call = k.call
    sezione("browser_locale")
    conv = "mock-locale"
    cartella = n_cfg.WORKSPACE_DIR / conv / "mock"
    cartella.mkdir(parents=True, exist_ok=True)
    (cartella / "index.html").write_text(
        "<!doctype html><html><head><title>Mock prova</title><link rel='stylesheet' href='stile.css'></head>"
        "<body><h1 id='h'>Mock</h1><a href='pagina2.html'>Seconda pagina</a><p id='esito'></p>"
        "<img src='img/logo.svg' id='logo'><script src='app.js'></script></body></html>"
    )
    (cartella / "stile.css").write_text("h1 { color: rgb(1, 2, 3); }")
    (cartella / "app.js").write_text(
        "document.getElementById('esito').textContent = 'Script eseguito, colore ' +"
        " getComputedStyle(document.getElementById('h')).color;"
        "fetch('collegamento.txt').then(r => {"
        " document.getElementById('esito').textContent += ' / fuori cartella: ' + r.status; });"
    )
    (cartella / "img").mkdir(exist_ok=True)
    (cartella / "img" / "logo.svg").write_text(
        "<svg xmlns='http://www.w3.org/2000/svg' width='40' height='40'><rect width='40' height='40'/></svg>"
    )
    (cartella / "pagina2.html").write_text("<title>Pagina due</title><p>Sono la seconda pagina del mock</p>")
    altra = n_cfg.WORKSPACE_DIR / "altra-conv"
    altra.mkdir(parents=True, exist_ok=True)
    (altra / "segreto.txt").write_text("SEGRETO-ALTRA-CONVERSAZIONE")
    (altra / "pagina.html").write_text("<p>SEGRETO-ALTRA-CONVERSAZIONE</p>")
    collegamento = cartella / "collegamento.txt"  # symlink verso un'altra conversazione: non va servito
    if not collegamento.is_symlink():
        collegamento.symlink_to(altra / "segreto.txt")

    t = testo(await call("naviga_apri", url="mock/index.html", id_conversazione=conv))
    check(
        "browser: mock della conversazione aperto con CSS e script relativi",
        "URL: https://workspace.invalid/mock/index.html" in t
        and "Titolo: Mock prova" in t
        and "Script eseguito, colore rgb(1, 2, 3)" in t,
        t,
    )
    t = testo(await call("naviga_azione", azione="stato", id_conversazione=conv))
    check("browser: niente file fuori dalla cartella della conversazione", "fuori cartella: 403" in t, t)
    t = testo(await call("naviga_azione", azione="clicca", testo="Seconda pagina", id_conversazione=conv))
    check("browser: link relativo tra pagine del mock", "Sono la seconda pagina del mock" in t, t)
    t = testo(await call("naviga_apri", url="../altra-conv/pagina.html", id_conversazione=conv))
    check("browser: percorso di un'altra conversazione rifiutato", "fuori dal workspace" in t, t)
    t = testo(await call("naviga_apri", url="https://workspace.invalid/pagina.html", id_conversazione=conv))
    check("browser: l'indirizzo interno punta solo alla propria cartella", "File non trovato" in t, t)
    t = testo(await call("naviga_apri", url="mock/manca.html", id_conversazione=conv))
    check("browser: file inesistente", "File non trovato" in t, t)
    await call("naviga_azione", azione="chiudi", id_conversazione=conv)

    r = await call("screenshot_pagina", url="mock", id_conversazione=conv)
    t = testo(r)
    check(
        "browser: screenshot di un mock (cartella -> index.html)",
        "Screenshot di 'Mock prova'" in t and any(getattr(c, "type", "") == "image" for c in r.content),
        t,
    )
    assoluto = cartella / "index.html"
    t = testo(await call("leggi_pagina_web", url=f"file://{assoluto}", id_conversazione=conv))
    check("browser: leggi_pagina_web su file:// dopo gli script", "Script eseguito" in t, t)
    t = testo(await call("leggi_pagina_web", url="https://workspace.invalid/mock/index.html"))
    check("browser: file locale senza id_conversazione rifiutato", "id_conversazione" in t, t)
    t = testo(await call("leggi_pagina_web", url="file:///etc/passwd", id_conversazione=conv))
    check("browser: file:// fuori dal workspace rifiutato", "fuori dal workspace" in t and "root:" not in t, t)
