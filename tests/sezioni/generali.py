"""Test end-to-end: area generali."""

from comune import (
    check,
    sezione,
    testo,
)

import nucleo.server as n_server


async def esegui(k):
    call = k.call
    # --- generali ---
    sezione("generali")
    t = testo(await call("data_ora_corrente"))
    check("data_ora", "Europe/Rome" in t and "settimana" in t, t)
    t = testo(await call("data_ora_corrente", fuso_orario="Mars/Base"))
    check("data_ora fuso errato", "sconosciuto" in t, t)
    t = testo(await call("calcola", espressione="12 * (3 + 4) / 2"))
    check("calcola base", t.endswith("= 42"), t)
    t = testo(await call("calcola", espressione="sqrt(16) + 2^10 + 250*15%"))
    check("calcola funzioni/%", t.endswith("= 1065.5"), t)
    t = testo(await call("calcola", espressione="0.1+0.2"))
    check("calcola float", t.endswith("= 0.3"), t)
    t = testo(await call("calcola", espressione="9**9**9"))
    check("calcola DoS bloccato", "non valida" in t, t)
    t = testo(await call("calcola", espressione="__import__('os').system('id')"))
    check("calcola injection bloccata", "non valida" in t, t)
    t = testo(await call("calcola", espressione="1/0"))
    check("calcola div0", "zero" in t, t)
    t = testo(await call("meteo", localita="Priolo Gargallo, Siracusa", giorni=2))
    check(
        "meteo per nome",
        "Priolo Gargallo" in t and "ADESSO" in t and "PREVISIONI" in t and "parzialmente nuvoloso" in t,
        t,
    )
    for nome, atteso in (("Barcellona", "ES"), ("Parigi", "FR"), ("Alessandria", "IT"), ("Nicosia", "IT")):
        t = testo(await call("meteo", localita=nome))
        check(
            f"meteo: '{nome}' è quella giusta tra le omonime",
            t.splitlines()[0].split(" (")[0].endswith(atteso),
            t[:200],
        )
    t = testo(await call("meteo", latitudine=37.1, longitudine=15.2))
    check("meteo per coordinate", "ADESSO" in t, t)
    t = testo(await call("converti_valuta", importo=100, da="eur", a="usd"))
    check("valuta (con fallback)", "108.32 USD" in t, t)
    t = testo(await call("cerca_online", query="test", tipo="notizie"))
    check("notizie RSS", "Notizia uno" in t and "Fonte A" in t, t)
    t = testo(await call("memoria", azione="salva", testo="L'utente ha una Opel Mokka-e", categoria="auto"))
    check("memoria salva", "Salvato" in t, t)
    t = testo(await call("memoria", azione="salva", testo="l'utente ha una opel mokka-e"))
    check("memoria no duplicati", "Già" in t, t)
    await call("memoria", azione="salva", testo="Il gatto si chiama Mokka", categoria="famiglia")
    t = testo(await call("memoria", azione="cerca", testo="opel mokka"))
    check("memoria cerca (più pertinente prima)", t.index("Opel") < t.index("gatto"), t)
    check("memoria nelle istruzioni", "Opel Mokka-e" in (n_server.mcp._mcp_server.instructions or ""))
    mid = t.split("[")[1].split("]")[0]
    t = testo(await call("memoria", azione="elimina", id=mid))
    check("memoria elimina", "eliminata" in t, t)
    check("memoria tolta dalle istruzioni", "Opel Mokka-e" not in (n_server.mcp._mcp_server.instructions or ""))
    t = testo(await call("memoria", azione="cerca"))
    check("memoria elenco recenti", "gatto" in t and "Opel" not in t, t)
