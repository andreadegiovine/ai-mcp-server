"""Test end-to-end: area link_file."""

import httpx
from comune import (
    DATA,
    W,
    check,
    patch_ovunque,
    sezione,
    testo,
)

import nucleo.browser as n_browser
import nucleo.link_file as n_link


async def esegui(k):
    call = k.call
    # --- link firmati ai file del workspace (immagini e documenti visibili nel client) ---
    sezione("link_file")
    r = await call("screenshot_pagina", url=W + "/articolo", id_conversazione="docs")
    t = testo(r)
    url_img = t.split("](")[1].split(")")[0] if "](" in t else ""
    check(
        "link: indirizzo ricavato dalla richiesta, senza configurazione",
        "![Screenshot di" in t and url_img.startswith("http://127.0.0.1:18000/file/"),
        t,
    )
    async with httpx.AsyncClient() as c:
        rr = await c.get(url_img)
        check(
            "link: immagine servita senza chiave API",
            rr.status_code == 200 and rr.headers["content-type"] == "image/png" and rr.content[:4] == b"\x89PNG",
            (rr.status_code, rr.headers),
        )
        t = testo(await call("link_file", percorso="relazione.docx", id_conversazione="docs"))
        url_doc = t.split("](")[1].split(")")[0]
        rr = await c.get(url_doc)
        check(
            "link: documento con link markdown, il browser decide se aprirlo o scaricarlo",
            "[relazione.docx](" in t
            and "![" not in t
            and rr.status_code == 200
            and rr.headers.get("content-disposition", "").startswith("inline")
            and "relazione.docx" in rr.headers.get("content-disposition", ""),
            (t, rr.headers),
        )
        (DATA / "workspace" / "docs" / "note.md").write_text("# Note\nciao")
        t_md = testo(await call("link_file", percorso="note.md", id_conversazione="docs"))
        rr = await c.get(t_md.split("](")[1].split(")")[0])
        check(
            "link: markdown e altri testi mostrati come testo nel browser",
            rr.status_code == 200
            and rr.headers["content-type"].startswith("text/plain")
            and rr.headers.get("content-disposition", "").startswith("inline"),
            rr.headers,
        )
        (DATA / "workspace" / "docs" / "pagina mock.html").write_text(
            "<title>Mock</title><p id='e'>statico</p><script>"
            "const e = document.getElementById('e'); e.textContent = 'script eseguito';"
            "fetch(location.origin + '/health').then(() => e.textContent += ' / server raggiunto')"
            ".catch(() => e.textContent += ' / server non raggiungibile');</script>"
        )
        t_html = testo(await call("link_file", percorso="pagina mock.html", id_conversazione="docs"))
        url_html = t_html.split("](")[1].split(")")[0]
        rr = await c.get(url_html)
        csp = rr.headers.get("content-security-policy", "")
        check(
            "link: pagina HTML con script in sandbox (origine opaca)",
            rr.status_code == 200 and "allow-scripts" in csp and "allow-same-origin" not in csp,
            rr.headers,
        )
        from playwright.async_api import async_playwright

        async with async_playwright() as pw:
            b = await pw.chromium.launch(executable_path=n_browser.CHROMIUM_PATH or None)
            try:
                pg = await b.new_page()
                await pg.goto(url_html)
                await pg.wait_for_function("document.body.innerText.includes('/')", timeout=5000)
                corpo = await pg.inner_text("body")
            finally:
                await b.close()
        check(
            "link: nel browser gli script del mock girano, ma non raggiungono il server",
            corpo == "script eseguito / server non raggiungibile",
            corpo,
        )
        rr = await c.get(url_html.rsplit("/", 1)[0] + "/stile.css")
        check("link: risorsa relativa di una pagina non confusa con la pagina", rr.status_code == 404, rr.status_code)
        manomesso = url_img.replace("/file/", "/file/x", 1)
        rr = await c.get(manomesso)
        check("link: token manomesso rifiutato", rr.status_code == 403, rr.status_code)
        n_link.MCP_URL_PUBBLICO = "http://127.0.0.1:18000"
        scaduto = n_link.crea_link(DATA / "workspace" / "docs" / "relazione.docx", giorni=-1)
        n_link.MCP_URL_PUBBLICO = ""
        rr = await c.get(scaduto)
        check("link: link scaduto", rr.status_code == 410, rr.status_code)
        rr = await c.get("http://127.0.0.1:18000/file/qualcosa/../../mcp_server.py")
        check("link: niente accesso a file fuori dal workspace", rr.status_code in (401, 403, 404), rr.status_code)
        rr = await c.post("http://127.0.0.1:18000/", json={})
        check("link: le altre rotte richiedono ancora la chiave", rr.status_code == 401, rr.status_code)
        t = testo(await call("link_file", percorso="relazione.docx", revoca=True, id_conversazione="docs"))
        rr = await c.get(url_doc)
        check("link: revocato non funziona più", rr.status_code == 403 and "disattivati" in t, (t, rr))
        t = testo(await call("link_file", percorso="relazione.docx", id_conversazione="docs"))
        rr = await c.get(t.split("](")[1].split(")")[0])
        rr2 = await c.get(url_img)
        check(
            "link: dopo la revoca i nuovi link e gli altri file funzionano",
            rr.status_code == 200 and rr2.status_code == 200,
            (rr.status_code, rr2.status_code),
        )
    r = await call("vedi_immagine", sorgente="scritta.png", id_conversazione="docs")
    check(
        "link: vedi_immagine su file locale da' un URL http",
        "](http://127.0.0.1:18000/file/" in testo(r),
        testo(r),
    )
    patch_ovunque("MCP_URL_PUBBLICO", "http://192.168.1.11:8000")
    try:
        t = testo(await call("link_file", percorso="relazione.docx", id_conversazione="docs"))
        check(
            "link: MCP_URL_PUBBLICO facoltativo sovrascrive l'indirizzo",
            "](http://192.168.1.11:8000/file/" in t,
            t,
        )
    finally:
        patch_ovunque("MCP_URL_PUBBLICO", "")
