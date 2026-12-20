"""Test end-to-end: area trasporto."""

from comune import (
    asyncio,
    check,
    importlib,
    os,
    serve,
    sezione,
    spec,
    sys,
    testo,
)
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


async def esegui(k):
    hdr, risponde, risposte, servers, tools = k.hdr, k.risponde, k.risposte, k.servers, k.tools
    # --- Server con ENABLE_ELICITATION=false (modalità stateless + JSON, quella originale) ---
    sezione("trasporto")
    os.environ["ENABLE_ELICITATION"] = "false"
    salvati = {k: v for k, v in sys.modules.items() if k.split(".")[0] in ("nucleo", "tools")}
    for k in salvati:
        del sys.modules[k]  # nuova istanza completa del server con la configurazione diversa
    srv_off = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv_off)
    sys.modules.update(salvati)
    os.environ.pop("ENABLE_ELICITATION")
    servers.append(await serve(srv_off.crea_app(), 18001))
    async with streamablehttp_client("http://127.0.0.1:18001/", headers=hdr) as (rd, wr, _):
        async with ClientSession(rd, wr, elicitation_callback=risponde) as s4:
            await s4.initialize()
            n_tool = len((await s4.list_tools()).tools)
            check("ENABLE_ELICITATION=false: server stateless funzionante", n_tool == len(tools), n_tool)
            t = testo(await s4.call_tool("calcola", {"espressione": "6*7"}))
            check("ENABLE_ELICITATION=false: tool normali", t.endswith("= 42"), t)
            ricevute = []

            async def cb(progress, total, message):
                ricevute.append(message)

            t = testo(
                await s4.call_tool(
                    "terminale_esegui",
                    {"comando": "sleep 2; echo fatto", "id_conversazione": "trasp"},
                    progress_callback=cb,
                )
            )
            check(
                "ENABLE_ELICITATION=false: risposta in streaming con l'avanzamento",
                "fatto" in t and ricevute == ["Avvio del comando…", "Comando in esecuzione"],
                (t, ricevute),
            )
            n_prima = len(risposte)
            t = testo(
                await asyncio.wait_for(s4.call_tool("chiedi_all_utente", {"domanda": "Quale?", "opzioni": "A|B"}), 10)
            )
            check(
                "ENABLE_ELICITATION=false: sempre domanda in chat, anche con client compatibile",
                "Frase da dire" in t and len(risposte) == n_prima,
                t,
            )
