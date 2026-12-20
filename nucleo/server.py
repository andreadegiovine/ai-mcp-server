"""Istanza del server MCP, decoratore dei tool e gestione uniforme degli errori."""

import functools
import inspect
import time
import traceback

from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations

from nucleo.avanzamento import segui_avanzamento
from nucleo.configurazione import (
    DISABLED_TOOLS,
    ENABLE_ELICITATION,
    MCP_HOST,
    MCP_PORT,
    logger,
    suggerimento_permessi,
)

ISTRUZIONI = """Sei un assistente con accesso a strumenti reali.
- Per informazioni attuali o incerte usa cerca_online e poi leggi_pagina_web sulle fonti migliori; cita le fonti.
- Per mostrare un'immagine all'utente scrivi nella risposta il markdown ![descrizione](url_immagine).
- Per mostrare un file del workspace (immagine, grafico, PDF) usa il link restituito dagli strumenti o da
  link_file: non scrivere mai un percorso locale come link, il client non può aprirlo.
- Per Home Assistant: trova prima l'entity_id con hass_cerca_entita, poi leggi o controlla.
  Per serrature, allarmi, garage o cancelli lo strumento chiede la conferma: fai la domanda all'utente e solo
  dopo il sì richiamalo con il codice_conferma ricevuto.
- Il workspace (terminale e file) è una cartella dedicata: lavora lì dentro. Passa sempre lo stesso
  id_conversazione a tutti gli strumenti della conversazione: file, terminale, GitHub e download partono
  tutti dalla cartella di quella conversazione.
- Salva con lo strumento memoria le preferenze stabili dell'utente quando le comunica.
- Rispondi sempre in italiano, senza inserire parole di altre lingue."""

mcp = FastMCP(
    name="mcp-server",
    instructions=ISTRUZIONI,
    host=MCP_HOST,
    port=MCP_PORT,
    streamable_http_path="/",
    # Con elicitation (default) serve la sessione, perché il server deve poter inviare una richiesta al client
    # durante l'esecuzione di un tool. Con ENABLE_ELICITATION=false ogni richiesta è autonoma. In entrambi i casi
    # la risposta è in streaming (SSE): ci viaggiano le notifiche di avanzamento dei tool lunghi, che con una
    # risposta JSON semplice andrebbero perse.
    stateless_http=not ENABLE_ELICITATION,
    json_response=False,
)

REGISTERED_TOOLS: list[str] = []

# Frase usata dai client vocali per i tool che non dichiarano annunci propri nel decoratore.
ANNUNCIO_DEFAULT = "Faccio una cosa…"

# Gruppi di strumenti attivi (ogni modulo di tools/ registra il proprio, es. FUNZIONALITA['hass'])
FUNZIONALITA: dict[str, bool] = {}


class UserError(Exception):
    """Errore 'previsto' da mostrare al modello senza traceback."""


def tool(
    name: str,
    description: str,
    *,
    title: str | None = None,
    group: str | None = None,
    read_only: bool | None = None,
    destructive: bool | None = None,
    annunci: list[str] | None = None,
    avanzamento: str | None = None,
):
    """Registra un tool MCP con gestione uniforme degli errori e feature-flag.

    'annunci' è l'array di frasi brevi da pronunciare da un client vocale prima dell'uso del tool:
    viene esposto al client nel campo standard 'meta' della definizione del tool, sotto la chiave
    'announcements'. Un client che non lo legge lo ignora; il server non lo usa per nulla.

    'avanzamento' segna un tool che può durare più di qualche secondo: è il messaggio iniziale delle notifiche
    di avanzamento (vedi nucleo/avanzamento.py), inviate se il client le chiede. Il tool deve avere il
    parametro 'ctx: Context', che l'SDK esclude dallo schema. Non è esposto al client.
    """

    def deco(fn):
        if avanzamento and "ctx" not in inspect.signature(fn).parameters:
            raise TypeError(f"Il tool '{name}' ha 'avanzamento' ma non il parametro ctx: Context")

        async def esegui(args, kwargs):
            if not avanzamento:
                return await fn(*args, **kwargs)
            async with segui_avanzamento(kwargs.get("ctx"), avanzamento):
                return await fn(*args, **kwargs)

        @functools.wraps(fn)
        async def wrapper(*args, **kwargs):
            t0 = time.monotonic()
            try:
                return await esegui(args, kwargs)
            except UserError as e:
                logger.info(f"[{name}] {e}")
                return f"{e}"
            except PermissionError as e:
                logger.error(f"[{name}] permessi insufficienti: {e}. {suggerimento_permessi()}")
                return (
                    f"Il server non ha i permessi per scrivere su {getattr(e, 'filename', '') or 'un file'}. "
                    f"L'amministratore deve correggere i permessi della cartella dati."
                )
            except Exception as e:
                logger.error(f"[{name}] errore: {e}\n{traceback.format_exc()}")
                return f"Errore durante l'esecuzione di '{name}': {type(e).__name__}: {e}"
            finally:
                logger.info(f"[{name}] completato in {time.monotonic() - t0:.2f}s")

        if name in DISABLED_TOOLS:
            logger.info(f"Tool '{name}' disabilitato da DISABLED_TOOLS")
            return wrapper
        if group and not FUNZIONALITA.get(group, True):
            return wrapper
        mcp.tool(
            name=name,
            title=title,
            description=description,
            annotations=ToolAnnotations(title=title, readOnlyHint=read_only, destructiveHint=destructive),
            meta={"announcements": annunci or [ANNUNCIO_DEFAULT]},
            structured_output=False,
        )(wrapper)
        _id_conversazione_obbligatorio(name, fn)
        REGISTERED_TOOLS.append(name)
        return wrapper

    return deco


def _id_conversazione_obbligatorio(name: str, fn) -> None:
    """Nello schema del tool segna id_conversazione come obbligatorio, se il tool lo richiede sempre."""
    from nucleo.workspace import IdConversazione

    p = inspect.signature(fn).parameters.get("id_conversazione")
    if p is None or p.annotation is not IdConversazione:
        return
    schema = mcp._tool_manager.get_tool(name).parameters
    vecchia = schema.get("properties", {}).get("id_conversazione", {})
    schema["properties"]["id_conversazione"] = {
        "type": "string",
        "title": vecchia.get("title", "Id Conversazione"),
        "description": vecchia.get("description", ""),
    }
    schema["required"] = [*schema.get("required", []), "id_conversazione"]


def client_supporta_moduli(ctx: Context | None) -> bool:
    """True se i moduli interattivi sono abilitati e il client dichiara il supporto all'elicitation."""
    if not ENABLE_ELICITATION or ctx is None:
        return False
    try:
        params = ctx.session.client_params
        return bool(params and params.capabilities and params.capabilities.elicitation is not None)
    except Exception:
        return False
