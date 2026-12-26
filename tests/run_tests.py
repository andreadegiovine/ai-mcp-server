"""
Test end-to-end del server MCP tramite un vero client MCP Streamable HTTP.

Avvia in locale un Home Assistant finto, un sito web finto (meteo, news, cambi, pagine, PDF, immagini), API e
gateway finti e il server MCP, poi chiama i tool come farebbe OpenWebUI. Non serve accesso a internet.
Le aree di test sono in tests/sezioni/ (un file per area), l'ambiente comune in tests/comune.py.

Uso:   python tests/run_tests.py                 tutta la suite
       python tests/run_tests.py timer musica    solo alcune aree (alcune usano file creati da quelle precedenti)
Richiede: le dipendenze di requirements.txt e Chromium per Playwright.
Variabile opzionale: CHROMIUM_PATH=/percorso/chrome se Playwright non trova il suo browser.
"""

import asyncio
import importlib
import re
import shutil
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))
from comune import (  # noqa: E402 - comune configura l'ambiente di prova all'import
    CONV_TEST,
    RIS,
    SENZA_ID,
    S,
    W,
    check,
    crea_distribuzioni,
    crea_remoti,
    mocks,
    serve,
    sezione,
    srv,
)
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

import tools.ambienti as t_amb

# Aree nell'ordine di esecuzione: prima della sessione MCP, dentro una sessione condivisa, dopo
PRIMA = ["autenticazione"]
IN_SESSIONE = [
    "generali",
    "avanzamento",
    "domande_chat",
    "rubrica_email_whatsapp",
    "web",
    "rete",
    "terminale",
    "cartelle_conversazione",
    "sandbox",
    "documenti",
    "link_file",
    "file_calcoli",
    "browser_locale",
    "github",
    "home_assistant",
    "hass_extra",
    "timer",
    "echo_bridge",
    "musica",
    "musica_locale",
    "annunci_radio",
    "echo_fine_processi",
    "eventi_echo",
    "posta_riepilogo",
]
DOPO = ["domande_modulo", "trasporto", "configurazione", "date_durate", "calendario", "navigazione", "annunci"]
AREE = PRIMA + IN_SESSIONE + DOPO


async def _esegui_area(nome: str, k: SimpleNamespace, solo: set[str] | None) -> None:
    if solo is not None and nome not in solo:
        return
    try:
        await importlib.import_module(f"sezioni.{nome}").esegui(k)
    except Exception as e:  # un'area che si interrompe non ferma le altre
        sezione(nome)
        check(f"area {nome} eseguita fino in fondo", False, f"{e!r}\n{traceback.format_exc()}")


async def esegui(solo: set[str] | None = None):
    """Esegue la suite (o solo le aree indicate) e restituisce i risultati (usata da pytest e da riga di comando)."""
    crea_remoti()
    mocks.DIST_DIR = S / "distribuzioni"
    crea_distribuzioni(mocks.DIST_DIR)
    t_amb.NODE_DIST_URL, t_amb.GO_URL, t_amb.UV_URL = W + "/dist/node", W + "/dist/go", W + "/dist/uv"
    servers = [
        await serve(mocks.hass_app, 18123),
        await serve(mocks.web_app, 18080),
        await serve(mocks.bridge_app, 18124),
        await serve(srv.crea_app(), 18000),
    ]
    hdr = {"Authorization": "Bearer chiave-test"}
    k = SimpleNamespace(servers=servers, hdr=hdr)
    for nome in PRIMA:
        await _esegui_area(nome, k, solo)

    async with streamablehttp_client("http://127.0.0.1:18000/", headers=hdr) as (rd, wr, _):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            tools = {t.name: t for t in (await s.list_tools()).tools}
            check("list_tools", len(tools) >= 30, list(tools))
            titoli_sporchi = [t.title for t in tools.values() if not re.fullmatch(r"[A-Za-zÀ-ÿ ]+", t.title or "")]
            check("titoli dei tool leggibili a voce (solo lettere e spazi)", not titoli_sporchi, titoli_sporchi)
            print("   tool:", len(tools))
            # I tool del workspace richiedono id_conversazione: nei test, se manca, si usa la conversazione "test"
            richiede_id = {n for n, t in tools.items() if "id_conversazione" in (t.inputSchema.get("required") or [])}

            def call(n, **a):
                if n in richiede_id and "id_conversazione" not in a:
                    a["id_conversazione"] = CONV_TEST
                elif a.get("id_conversazione") is SENZA_ID:
                    a.pop("id_conversazione")
                return s.call_tool(n, a)

            k.s, k.tools, k.richiede_id, k.call = s, tools, richiede_id, call
            for nome in IN_SESSIONE:
                await _esegui_area(nome, k, solo)

    for nome in DOPO:
        await _esegui_area(nome, k, solo)

    for sv, task in reversed(servers):
        sv.should_exit = True
        await task
    ok = sum(r[2] for r in RIS)
    print(f"\n=== {ok}/{len(RIS)} test superati ===")
    shutil.rmtree(S, ignore_errors=True)
    return RIS


def main():
    richieste = set(sys.argv[1:]) or None
    sconosciute = (richieste or set()) - set(AREE)
    if sconosciute:
        sys.exit(f"Aree sconosciute: {', '.join(sorted(sconosciute))}. Disponibili: {', '.join(AREE)}")
    risultati = asyncio.run(esegui(richieste))
    sys.exit(0 if all(r[2] for r in risultati) else 1)


if __name__ == "__main__":
    main()
