"""
Test della navigazione persistente (tools/navigazione_web.py): si avvia con
'python tests/navigazione.py' (nome volutamente senza prefisso test_, per non essere raccolto
da pytest insieme alla suite e2e, che condivide lo stesso processo). Usa un piccolo sito web locale
(e quindi WEB_ALLOW_PRIVATE_URLS=true) e il Chromium di Playwright del server.
"""

import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

# Configurazione PRIMA di importare il server: cartella dati temporanea e URL locali consentiti
_TMP = tempfile.mkdtemp(prefix="test-naviga-")
os.environ["DATA_DIR"] = _TMP
os.environ["WEB_ALLOW_PRIVATE_URLS"] = "true"
os.environ["NAVIGA_TIMEOUT_INATTIVITA"] = "10"

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import nucleo.rete as n_rete  # noqa: E402
import tools.navigazione_web as t_nav  # noqa: E402

RIS = []


def check(nome, condizione, dettaglio=""):
    RIS.append((nome, bool(condizione), dettaglio))
    print(("OK  " if condizione else "FAIL") + f" {nome}" + (f"  -> {str(dettaglio)[:300]}" if not condizione else ""))


# --- piccolo sito locale ---
PAG_HOME = """<!doctype html><html><head><title>Home</title></head><body>
<h1>Benvenuto</h1>
<a href="/pagina2.html">Vai a pagina 2</a>
<form action="/cerca"><input name="q" placeholder="cerca qui"><button type="submit">Cerca</button></form>
</body></html>"""

PAG_DUE = """<!doctype html><html><head><title>Pagina 2</title></head><body>
<h1>Sezione due</h1><p>Contenuto della pagina due.</p><a href="/">Torna a home</a></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _srv(self, codice, corpo, tipo="text/html; charset=utf-8"):
        self.send_response(codice)
        self.send_header("Content-Type", tipo)
        self.end_headers()
        self.wfile.write(corpo.encode("utf-8"))

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._srv(200, PAG_HOME)
        elif self.path == "/pagina2.html":
            self._srv(200, PAG_DUE)
        elif self.path.startswith("/cerca"):
            q = self.path.split("q=")[1] if "q=" in self.path else ""
            self._srv(200, f"<html><head><title>Risultati</title></head><body>Risultati per: {q}</body></html>")
        else:
            self._srv(404, "<html><body>Non trovato</body></html>")


def _estrai_testo(risultato):
    if isinstance(risultato, str):
        return risultato
    return "\n".join(x.text for x in risultato if hasattr(x, "text"))


async def main():
    sito = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=sito.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{sito.server_address[1]}"
    conv = "test-naviga"

    # 1. nessuna pagina aperta
    t = _estrai_testo(await t_nav.naviga_stato(id_conversazione=conv))
    check("stato senza pagina aperta", "Nessuna pagina aperta" in t, t)
    t = _estrai_testo(await t_nav.naviga_azione(azione="indietro", id_conversazione=conv))
    check("azione senza pagina aperta", "Nessuna pagina aperta" in t, t)

    # 2. apertura
    t = _estrai_testo(await t_nav.naviga_apri(url=base_url + "/", id_conversazione=conv))
    check("apri: url, titolo e testo", "URL:" in t and "Titolo: Home" in t and "Benvenuto" in t, t)

    # 3. schema non consentito
    t = _estrai_testo(await t_nav.naviga_apri(url="ftp://esempio.com/file", id_conversazione=conv))
    check("apri: schema non http/https rifiutato", "rifiutato" in t.lower(), t)

    # 4. URL di rete locale rifiutato quando WEB_ALLOW_PRIVATE_URLS=false
    n_rete.WEB_ALLOW_PRIVATE_URLS = False
    try:
        t = _estrai_testo(await t_nav.naviga_apri(url=base_url + "/", id_conversazione=conv))
        check("apri: rete locale rifiutata con flag false", "rifiutato" in t.lower(), t)
    finally:
        n_rete.WEB_ALLOW_PRIVATE_URLS = True

    # 5. click su un link per testo -> naviga
    t = _estrai_testo(await t_nav.naviga_azione(azione="clicca", testo="Vai a pagina 2", id_conversazione=conv))
    check("clicca per testo: naviga alla pagina 2", "/pagina2.html" in t and "Sezione due" in t, t)

    # 6. indietro / avanti
    t = _estrai_testo(await t_nav.naviga_azione(azione="indietro", id_conversazione=conv))
    check("indietro torna alla home", "Titolo: Home" in t, t)
    t = _estrai_testo(await t_nav.naviga_azione(azione="avanti", id_conversazione=conv))
    check("avanti torna alla pagina 2", "Sezione due" in t, t)
    await t_nav.naviga_azione(azione="indietro", id_conversazione=conv)

    # 7. scrivi in un campo (per selettore) + click sul pulsante -> form inviato
    t = _estrai_testo(
        await t_nav.naviga_azione(azione="scrivi", selettore='input[name="q"]', valore="ravioli", id_conversazione=conv)
    )
    check("scrivi nel campo", "Non trovo il campo" not in t, t)
    t = _estrai_testo(await t_nav.naviga_azione(azione="clicca", testo="Cerca", id_conversazione=conv))
    check("clicca sul pulsante: form inviato", "Risultati per: ravioli" in t, t)

    # 8. scrivi per nome del campo (placeholder) + premi Invio -> invio del form
    await t_nav.naviga_azione(azione="indietro", id_conversazione=conv)
    t = _estrai_testo(await t_nav.naviga_azione(azione="scrivi", testo="cerca", valore="pizza", id_conversazione=conv))
    check("scrivi per placeholder", "Non trovo il campo" not in t, t)
    t = _estrai_testo(await t_nav.naviga_azione(azione="premi", valore="Enter", id_conversazione=conv))
    check("premi Enter: form inviato", "Risultati per: pizza" in t, t)

    # 9. errori utili
    t = _estrai_testo(await t_nav.naviga_azione(azione="clicca", testo="Elemento magico", id_conversazione=conv))
    check("click su elemento assente: errore con candidati", "Non trovo un elemento" in t, t)
    t = _estrai_testo(await t_nav.naviga_azione(azione="salta", id_conversazione=conv))
    check("azione sconosciuta: messaggio con le azioni valide", "non riconosciuta" in t, t)

    # 10. screenshot nel workspace della conversazione
    await t_nav.naviga_azione(azione="indietro", id_conversazione=conv)
    t = _estrai_testo(await t_nav.naviga_stato(screenshot=True, id_conversazione=conv))
    conv_dir = Path(_TMP) / "workspace" / conv
    foto = list((conv_dir / "screenshot").glob("naviga_*.png")) if conv_dir.exists() else []
    check("stato con screenshot: file nel workspace", bool(foto) and foto[0].stat().st_size > 0, foto)

    # 11. sessione persistente tra le chiamate
    t1 = _estrai_testo(await t_nav.naviga_stato(id_conversazione=conv))
    t2 = _estrai_testo(await t_nav.naviga_stato(id_conversazione=conv))
    check("stato ripetuto: stessa pagina ancora viva", "URL:" in t1 and t1 == t2, (t1, t2))

    # 12. chiusura e riapertura
    t = _estrai_testo(await t_nav.naviga_chiudi(id_conversazione=conv))
    check("chiudi", "chiusa" in t, t)
    t = _estrai_testo(await t_nav.naviga_stato(id_conversazione=conv))
    check("dopo chiudi: nessuna pagina", "Nessuna pagina aperta" in t, t)
    t = _estrai_testo(await t_nav.naviga_apri(url=base_url + "/", id_conversazione=conv))
    check("riapertura dopo chiudi", "Titolo: Home" in t, t)

    # 13. pagina con errore HTTP
    t = _estrai_testo(await t_nav.naviga_apri(url=base_url + "/inesistente", id_conversazione=conv))
    check("apri: HTTP 404 segnalato", "404" in t, t)

    # 14. timeout di inattività
    originale = t_nav.NAVIGA_TIMEOUT_INATTIVITA
    try:
        t_nav.NAVIGA_TIMEOUT_INATTIVITA = 0
        t = _estrai_testo(await t_nav.naviga_stato(id_conversazione=conv))
        check("timeout inattivita: sessione chiusa", "Nessuna pagina aperta" in t, t)
    finally:
        t_nav.NAVIGA_TIMEOUT_INATTIVITA = originale

    # 15. numero massimo di pagine
    originale = t_nav.NAVIGA_MAX_PAGINE
    try:
        t_nav.NAVIGA_MAX_PAGINE = 1
        await t_nav.naviga_apri(url=base_url + "/", id_conversazione="conv-a")
        await t_nav.naviga_apri(url=base_url + "/", id_conversazione="conv-b")
        t = _estrai_testo(await t_nav.naviga_stato(id_conversazione="conv-a"))
        check("max pagine: la sessione piu vecchia viene chiusa", "Nessuna pagina aperta" in t, t)
        t = _estrai_testo(await t_nav.naviga_stato(id_conversazione="conv-b"))
        check("max pagine: l'ultima resta viva", "Titolo: Home" in t, t)
    finally:
        t_nav.NAVIGA_MAX_PAGINE = originale
        for c in ("conv-a", "conv-b", conv):
            await t_nav.naviga_chiudi(id_conversazione=c)

    # 16. screenshot senza id_conversazione: va nel workspace globale (come screenshot_pagina)
    await t_nav.naviga_apri(url=base_url + "/")
    t = _estrai_testo(await t_nav.naviga_stato(screenshot=True))
    foto_globali = list((Path(_TMP) / "workspace" / "screenshot").glob("naviga_*.png"))
    check("screenshot senza id_conversazione: salvato nel workspace globale", bool(foto_globali), foto_globali)
    await t_nav.naviga_chiudi()

    await t_nav.BROWSER.chiudi()
    sito.shutdown()

    ok = sum(1 for _, v, _ in RIS if v)
    print(f"\n=== {ok}/{len(RIS)} test superati ===")
    return ok == len(RIS)


if __name__ == "__main__":
    sys.exit(0 if __import__("asyncio").run(main()) else 1)
