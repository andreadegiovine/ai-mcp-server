"""Test end-to-end: area domande_utente."""

from comune import (
    SMTP_LOG,
    check,
    sezione,
    testo,
)
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

import nucleo.configurazione as n_cfg


async def esegui(k):
    hdr = k.hdr
    # --- Domande con modulo interattivo (elicitation MCP, attiva di default sul server principale) ---
    sezione("domande_utente")
    from mcp import types as mtypes

    check("elicitation attiva di default", n_cfg.ENABLE_ELICITATION is True)
    risposte = []

    async def risponde(context, params):
        risposte.append(params)
        schema = params.requestedSchema["properties"]
        if "Rifiuta" in params.message:
            return mtypes.ElicitResult(action="decline")
        if "conferma" in schema:
            return mtypes.ElicitResult(action="accept", content={"conferma": "NON CONFERMARE" not in params.message})
        if "scelte" in schema:
            return mtypes.ElicitResult(action="accept", content={"scelte": ["Cucina", "Bagno"]})
        if "scelta" in schema:
            return mtypes.ElicitResult(action="accept", content={"scelta": schema["scelta"]["enum"][1]})
        return mtypes.ElicitResult(action="accept", content={"risposta": "Micio"})

    async with streamablehttp_client("http://127.0.0.1:18000/", headers=hdr) as (rd, wr, _):
        async with ClientSession(rd, wr, elicitation_callback=risponde) as s2:
            await s2.initialize()
            t = testo(
                await s2.call_tool(
                    "chiedi_all_utente", {"domanda": "Quale versione?", "opzioni": "Originale|Live|Remaster"}
                )
            )
            check("elicitation: scelta singola dal modulo", "ha scelto: Live" in t, t)
            sch = risposte[-1].requestedSchema["properties"]
            check(
                "elicitation: schema con enum + campo libero",
                sch["scelta"]["enum"] == ["Originale", "Live", "Remaster"] and "risposta" in sch,
                sch,
            )
            t = testo(
                await s2.call_tool(
                    "chiedi_all_utente",
                    {
                        "domanda": "Quali stanze?",
                        "opzioni": ["Cucina", "Bagno", "Camera"],
                        "scelta_multipla": True,
                        "risposta_libera": False,
                    },
                )
            )
            check("elicitation: scelta multipla", "Cucina, Bagno" in t, t)
            t = testo(await s2.call_tool("chiedi_all_utente", {"domanda": "Come si chiama il gatto?"}))
            check("elicitation: risposta libera", "ha risposto: Micio" in t, t)
            t = testo(await s2.call_tool("chiedi_all_utente", {"domanda": "Rifiuta questa domanda"}))
            check("elicitation: utente rifiuta", "preferito non rispondere" in t, t)
            n_inv = len([x for x in SMTP_LOG if x[0] == "send"])
            t = testo(await s2.call_tool("invia_email", {"destinatario": "io", "oggetto": "Test", "testo": "Ciao"}))
            check(
                "elicitation: conferma invio email con modulo",
                "Email inviata" in t
                and len([x for x in SMTP_LOG if x[0] == "send"]) == n_inv + 1
                and "Mando la mail a andrea@example.com?" in risposte[-1].message,
                t,
            )
            t = testo(await s2.call_tool("invia_email", {"destinatario": "io", "testo": "NON CONFERMARE"}))
            check(
                "elicitation: invio non confermato dal modulo",
                "annullata" in t and len([x for x in SMTP_LOG if x[0] == "send"]) == n_inv + 1,
                t,
            )
    # client senza supporto elicitation -> ripiego sulla domanda in chat
    async with streamablehttp_client("http://127.0.0.1:18000/", headers=hdr) as (rd, wr, _):
        async with ClientSession(rd, wr) as s3:
            await s3.initialize()
            t = testo(await s3.call_tool("chiedi_all_utente", {"domanda": "Quale versione?", "opzioni": "A|B"}))
            check("elicitation: client non compatibile -> domanda in chat", "Frase da dire" in t, t)
    k.risponde = risponde
    k.risposte = risposte
