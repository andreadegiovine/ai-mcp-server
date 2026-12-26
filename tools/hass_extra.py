"""Strumenti di Home Assistant per liste (todo), telecamere e notifiche sul telefono dell'utente."""

import asyncio
from typing import Any, Literal

from mcp.types import ImageContent, TextContent

from nucleo.configurazione import env_str
from nucleo.invii import registra_invio
from nucleo.rete import immagine_a_contenuto
from nucleo.server import FUNZIONALITA, UserError, tool
from nucleo.utilita import normalizza
from tools.home_assistant import (
    HASS_ALLOWED_ENTITIES,
    HASS_BLOCKED_ENTITIES,
    HASS_READ_ONLY,
    client_hass,
    corrisponde_pattern,
    valida_entity,
)

# Servizio di notifica dell'app di Home Assistant sul telefono dell'utente, es. notify.mobile_app_pixel_8
HASS_NOTIFY_SERVICE = env_str("HASS_NOTIFY_SERVICE")
FUNZIONALITA["notifica_telefono"] = FUNZIONALITA["hass"] and "." in HASS_NOTIFY_SERVICE


def _controlla_permessi(entity_id: str) -> None:
    """Applica le liste di sicurezza (HASS_BLOCKED_ENTITIES / HASS_ALLOWED_ENTITIES) a un'entità."""
    valida_entity(entity_id)
    if corrisponde_pattern(entity_id, HASS_BLOCKED_ENTITIES):
        raise UserError(f"L'entità {entity_id} è bloccata dalla configurazione di sicurezza.")
    if HASS_ALLOWED_ENTITIES and not corrisponde_pattern(entity_id, HASS_ALLOWED_ENTITIES):
        raise UserError(f"L'entità {entity_id} non è nell'elenco delle entità consentite.")


def _nome(e: dict) -> str:
    return (e.get("attributes") or {}).get("friendly_name") or e["entity_id"]


# ----------------------------------------------------------------------------- liste (todo)
async def _liste_disponibili() -> list[dict]:
    stati = await asyncio.to_thread(client_hass().stati)
    return [
        e
        for e in stati
        if e["entity_id"].startswith("todo.") and not corrisponde_pattern(e["entity_id"], HASS_BLOCKED_ENTITIES)
    ]


async def _trova_lista(lista: str) -> dict:
    liste = await _liste_disponibili()
    if not liste:
        raise UserError("In Home Assistant non c'è nessuna lista (entità todo).")
    n = normalizza(lista)
    if not n:
        if len(liste) == 1:
            return liste[0]
        spesa = [e for e in liste if "spesa" in normalizza(_nome(e) + " " + e["entity_id"])]
        if len(spesa) == 1:
            return spesa[0]
        raise UserError("Quale lista? Disponibili: " + ", ".join(_nome(e) for e in liste))
    for e in liste:
        if n in (normalizza(e["entity_id"]), normalizza(_nome(e))):
            return e
    trovate = [e for e in liste if all(p in normalizza(_nome(e) + " " + e["entity_id"]) for p in n.split())]
    if len(trovate) == 1:
        return trovate[0]
    disponibili = ", ".join(_nome(e) for e in (trovate or liste))
    raise UserError(f"Lista '{lista}' {'ambigua' if trovate else 'non trovata'}. Disponibili: {disponibili}")


async def _voci(entity_id: str, tutte: bool = False) -> list[dict]:
    dati: dict[str, Any] = {"entity_id": entity_id}
    if not tutte:
        dati["status"] = ["needs_action"]
    r = await asyncio.to_thread(client_hass().chiama_servizio, "todo", "get_items", dati, True)
    risposta = (r or {}).get("service_response", {}) if isinstance(r, dict) else {}
    return (risposta.get(entity_id) or {}).get("items", [])


def _trova_voce(voci: list[dict], elemento: str) -> dict:
    n = normalizza(elemento)
    esatte = [v for v in voci if normalizza(v.get("summary", "")) == n]
    simili = esatte or [v for v in voci if n and n in normalizza(v.get("summary", ""))]
    if len(simili) == 1:
        return simili[0]
    if not simili:
        raise UserError(f"'{elemento}' non è nella lista.")
    raise UserError(f"Più voci corrispondono a '{elemento}': " + ", ".join(v["summary"] for v in simili))


@tool(
    "liste",
    title="Liste della casa",
    description=(
        "Liste di Home Assistant (lista della spesa, cose da fare...). azione='leggi' mostra le voci da fare "
        "di 'lista' (nome o entity_id; vuoto = la lista della spesa o l'unica lista); 'elenca' mostra le liste "
        "disponibili; 'aggiungi' aggiunge 'elemento' (più voci separate da virgola); 'completa' spunta "
        "'elemento'; 'rimuovi' lo cancella."
    ),
    group="hass",
    annunci=[
        "Controllo la lista…",
        "Aggiorno la lista…",
        "Guardo la lista della spesa…",
        "Sistemo la lista…",
    ],
)
async def liste(
    azione: Literal["leggi", "elenca", "aggiungi", "completa", "rimuovi"] = "leggi",
    lista: str = "",
    elemento: str = "",
) -> str:
    h = client_hass()
    if azione == "elenca":
        disponibili = await _liste_disponibili()
        if not disponibili:
            return "Nessuna lista in Home Assistant."
        return "Liste:\n" + "\n".join(f"- {_nome(e)} ({e['entity_id']}): {e['state']} da fare" for e in disponibili)
    e = await _trova_lista(lista)
    eid, nome = e["entity_id"], _nome(e)
    _controlla_permessi(eid)
    if azione == "leggi":
        voci = await _voci(eid)
        if not voci:
            return f"La lista «{nome}» è vuota."
        return f"«{nome}» ({len(voci)} da fare):\n" + "\n".join(f"- {v['summary']}" for v in voci)
    if HASS_READ_ONLY:
        raise UserError("Home Assistant è configurato in sola lettura (HASS_READ_ONLY=true).")
    if not elemento.strip():
        raise UserError("Indica l'elemento.")
    if azione == "aggiungi":
        nuove = [x.strip() for x in elemento.split(",") if x.strip()][:30]
        for voce in nuove:
            await asyncio.to_thread(h.chiama_servizio, "todo", "add_item", {"entity_id": eid, "item": voce[:200]})
        h.registra_audit(f"LISTA {eid} aggiunti {nuove}")
        return f"Aggiunto a «{nome}»: {', '.join(nuove)}."
    voce = _trova_voce(await _voci(eid, tutte=azione == "rimuovi"), elemento)
    if azione == "completa":
        dati = {"entity_id": eid, "item": voce.get("uid") or voce["summary"], "status": "completed"}
        await asyncio.to_thread(h.chiama_servizio, "todo", "update_item", dati)
        h.registra_audit(f"LISTA {eid} completato «{voce['summary']}»")
        return f"Spuntato «{voce['summary']}» da «{nome}»."
    dati = {"entity_id": eid, "item": voce.get("uid") or voce["summary"]}
    await asyncio.to_thread(h.chiama_servizio, "todo", "remove_item", dati)
    h.registra_audit(f"LISTA {eid} rimosso «{voce['summary']}»")
    return f"Tolto «{voce['summary']}» da «{nome}»."


# ----------------------------------------------------------------------------- telecamere
@tool(
    "hass_telecamera",
    title="Immagine della telecamera",
    description=(
        "Scatta un'istantanea da una telecamera di Home Assistant (entity_id camera.*) e la allega, così puoi "
        "VEDERE cosa inquadra e descriverlo (es. 'c'è qualcuno davanti al cancello?'). Senza entity_id elenca "
        "le telecamere disponibili."
    ),
    group="hass",
    read_only=True,
    annunci=[
        "Guardo la telecamera…",
        "Controllo cosa si vede…",
        "Prendo un'immagine dalla telecamera…",
        "Do un'occhiata alla telecamera…",
    ],
)
async def hass_telecamera(entity_id: str = "") -> list | str:
    h = client_hass()
    stati = await asyncio.to_thread(h.stati)
    camere = {
        e["entity_id"]: e
        for e in stati
        if e["entity_id"].startswith("camera.") and not corrisponde_pattern(e["entity_id"], HASS_BLOCKED_ENTITIES)
    }
    eid = entity_id.strip().lower()
    if not eid:
        if not camere:
            return "Nessuna telecamera disponibile (o tutte bloccate da HASS_BLOCKED_ENTITIES)."
        return "Telecamere:\n" + "\n".join(f"- {_nome(e)} ({i}): {e['state']}" for i, e in camere.items())
    if not eid.startswith("camera."):
        raise UserError("Indica una telecamera (entity_id camera.*); senza entity_id le elenco.")
    _controlla_permessi(eid)
    if eid not in camere:
        raise UserError(f"Telecamera '{eid}' inesistente. Disponibili: {', '.join(camere) or 'nessuna'}")
    dati = await asyncio.to_thread(h.immagine_telecamera, eid)
    try:
        immagine: ImageContent = await asyncio.to_thread(immagine_a_contenuto, dati, 1024)
    except UserError:
        raise
    except Exception as e:
        raise UserError(f"La telecamera non ha restituito un'immagine valida ({type(e).__name__}).")
    h.registra_audit(f"TELECAMERA {eid} immagine letta")
    return [TextContent(type="text", text=f"Istantanea di {_nome(camere[eid])} ({eid}):"), immagine]


# ----------------------------------------------------------------------------- notifica sul telefono
@tool(
    "notifica_telefono",
    title="Notifica sul telefono",
    description=(
        "Invia una notifica push al telefono dell'utente tramite l'app di Home Assistant (es. 'ricordamelo sul "
        "telefono', 'mandami il link sul cellulare'). Solo all'utente stesso: per altre persone usa email o "
        "WhatsApp."
    ),
    group="notifica_telefono",
    annunci=[
        "Ti mando una notifica…",
        "Invio la notifica al telefono…",
        "Avviso il tuo telefono…",
        "Preparo la notifica…",
    ],
)
async def notifica_telefono(messaggio: str, titolo: str = "") -> str:
    if not messaggio.strip():
        raise UserError("Il messaggio è vuoto.")
    await invia_notifica(messaggio, titolo)
    return "Notifica inviata al telefono."


async def invia_notifica(messaggio: str, titolo: str = "") -> None:
    """Notifica push sul telefono dell'utente (anche per gli avvisi del server)."""
    dominio, servizio = HASS_NOTIFY_SERVICE.split(".", 1)
    dati: dict[str, Any] = {"message": messaggio.strip()[:1000]}
    if titolo.strip():
        dati["title"] = titolo.strip()[:100]
    await asyncio.to_thread(client_hass().chiama_servizio, dominio, servizio, dati)
    registra_invio(f"NOTIFICA telefono {HASS_NOTIFY_SERVICE}: {messaggio.strip()[:200]}")
