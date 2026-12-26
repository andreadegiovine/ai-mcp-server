"""Strumento: invio di messaggi WhatsApp tramite il gateway OpenWA, con conferma obbligatoria."""

import asyncio
import base64
from typing import Literal
from urllib.parse import quote

import requests
from mcp.server.fastmcp import Context

from nucleo.avanzamento import avanza
from nucleo.configurazione import env_bool, env_str
from nucleo.invii import (
    ALLEGATI_MAX_MB,
    InvioNonPartito,
    carica_allegato,
    chiedi_conferma,
    controlla_allegati,
    invio_da_ripetere,
    lista_testi,
    nomi_allegati,
    prendi_attesa,
    registra_invio,
)
from nucleo.server import FUNZIONALITA, UserError, tool
from nucleo.utilita import tronca
from nucleo.workspace import IdConversazioneFacoltativo
from tools.rubrica import RE_TELEFONO, risolvi_destinatario, telefono_leggibile

OPENWA_URL = env_str("OPENWA_URL").rstrip("/")
OPENWA_API_KEY = env_str("OPENWA_API_KEY")
OPENWA_SESSION_ID = env_str("OPENWA_SESSION_ID")
FUNZIONALITA["whatsapp"] = env_bool("ENABLE_WHATSAPP", True) and bool(OPENWA_URL and OPENWA_SESSION_ID)


# --- WhatsApp -----------------------------------------------------------------
def _openwa_invia(azione: Literal["send-text", "send-image"], corpo: dict) -> None:
    """POST verso il gateway OpenWA, con errori comprensibili."""
    url = f"{OPENWA_URL}/api/sessions/{quote(OPENWA_SESSION_ID, safe='')}/messages/{azione}"
    headers = {"X-API-Key": OPENWA_API_KEY} if OPENWA_API_KEY else {}
    try:
        r = requests.post(url, json=corpo, headers=headers, timeout=60)
    except requests.exceptions.ReadTimeout:
        raise UserError(
            "Il gateway WhatsApp non ha risposto in tempo: il messaggio potrebbe essere partito. Fai controllare "
            "la chat prima di riprovare."
        )
    except requests.exceptions.RequestException as e:
        raise InvioNonPartito(f"Gateway WhatsApp (OpenWA) non raggiungibile su {OPENWA_URL}: {type(e).__name__}")
    if r.status_code in (401, 403):
        raise InvioNonPartito("Chiave del gateway WhatsApp non valida o senza permessi (OPENWA_API_KEY).")
    if r.status_code == 404:
        raise InvioNonPartito(
            f"Il gateway OpenWA non trova la sessione '{OPENWA_SESSION_ID}': "
            f"OPENWA_SESSION_ID deve essere l'ID della sessione, non il nome."
        )
    if r.status_code >= 400:
        raise InvioNonPartito(
            f"Il gateway OpenWA ha risposto HTTP {r.status_code}: {r.text[:200]} (la sessione è collegata al telefono?)"
        )


def _invia_whatsapp_sync(dati: dict) -> None:
    """Invia testo e immagini; ogni parte partita esce da 'dati', così dopo un errore resta solo quella mancante."""
    chat = dati["numero"].lstrip("+") + "@c.us"
    if dati["testo"]:
        avanza("Invio del messaggio WhatsApp")
        _openwa_invia("send-text", {"chatId": chat, "text": dati["testo"]})
        dati["testo"] = ""
    residuo = ALLEGATI_MAX_MB * 1024 * 1024
    totale = len(dati["immagini"])
    for i in range(1, totale + 1):
        sorgente = dati["immagini"][0]
        avanza(f"Invio l'immagine {i} di {totale}", i, totale)
        contenuto, nome, mime = carica_allegato(sorgente, residuo)
        residuo -= len(contenuto)
        if not mime.startswith("image/"):
            raise UserError(f"'{sorgente}' non è un'immagine ({mime}).")
        _openwa_invia(
            "send-image",
            {
                "chatId": chat,
                "base64": base64.b64encode(contenuto).decode(),
                "mimetype": mime,
                "filename": nome,
                "caption": "",
            },
        )
        dati["immagini"].pop(0)


async def _invia_whatsapp(dati: dict, id_conversazione: str | None) -> None:
    """Invia e, se si ferma a metà, registra e dice cosa è partito e cosa no."""
    resto = {**dati, "immagini": list(dati["immagini"])}
    try:
        await asyncio.to_thread(_invia_whatsapp_sync, resto)
    except Exception as e:
        n = len(dati["immagini"]) - len(resto["immagini"])
        partiti = (["il testo"] if dati["testo"] and not resto["testo"] else []) + ([f"{n} immagini"] if n else [])
        messaggio = str(e) if isinstance(e, UserError) else f"Invio non riuscito: {type(e).__name__}: {e}"
        if partiti:
            registra_invio(f"WHATSAPP a={dati['numero']} immagini={n} (invio incompleto)")
            messaggio = (
                f"Invio incompleto: {' e '.join(partiti)} su WhatsApp sono già arrivati, il resto no "
                f"({nomi_allegati(resto['immagini'])}). {messaggio}"
            )
        if isinstance(e, InvioNonPartito):  # il codice nuovo invia solo la parte mancante
            raise invio_da_ripetere(
                InvioNonPartito(messaggio), "whatsapp", resto, "invia_whatsapp", id_conversazione
            ) from e
        raise UserError(messaggio) from e


@tool(
    "invia_whatsapp",
    title="Invia messaggio WhatsApp",
    description=(
        "Invia un messaggio WhatsApp con testo e/o immagini (es. 'cerca immagini di X e mandamele su WhatsApp': "
        "passa gli URL trovati con cerca_online(tipo='immagini') in 'immagini'). destinatario: 'io' per l'utente "
        "stesso, il nome "
        "di un contatto della rubrica oppure un numero. Se il numero non è in rubrica lo strumento ti dice cosa "
        "chiedere all'utente e di salvarlo con rubrica (azione='salva'). L'invio richiede SEMPRE la "
        "conferma dell'utente: "
        "la prima chiamata prepara il messaggio e ti restituisce la domanda di conferma; solo dopo il sì "
        "dell'utente richiami lo strumento con il codice_conferma ricevuto. Le immagini possono essere anche file "
        "del workspace (con id_conversazione, relativi alla cartella della conversazione)."
    ),
    group="whatsapp",
    destructive=True,
    annunci=[
        "Preparo il messaggio WhatsApp…",
        "Compongo il messaggio…",
        "Preparo l'invio…",
        "Scrivo il messaggio…",
        "Preparo l'invio del messaggio…",
    ],
    avanzamento="Preparo il messaggio WhatsApp…",
)
async def invia_whatsapp(
    destinatario: str = "io",
    testo: str = "",
    immagini: list[str] | str | None = None,
    codice_conferma: str = "",
    id_conversazione: IdConversazioneFacoltativo = None,
    ctx: Context | None = None,
) -> str:
    if codice_conferma.strip():
        dati = prendi_attesa(codice_conferma, "whatsapp", id_conversazione)
    else:
        lista = await asyncio.to_thread(controlla_allegati, lista_testi(immagini), id_conversazione)
        if not testo.strip() and not lista:
            raise UserError("Indica il testo del messaggio e/o le immagini da inviare.")
        numero, chiave, messaggio = await asyncio.to_thread(risolvi_destinatario, destinatario, "telefono")
        if not numero:
            return messaggio
        dati = {"numero": numero, "chiave": chiave, "testo": testo.strip()[:4000], "immagini": lista}
        chi = "" if chiave == "io" or RE_TELEFONO.match(chiave) else f"a {chiave} "
        cosa = "il messaggio" + (
            f" con {len(lista)} immagini" if len(lista) > 1 else " con un'immagine" if lista else ""
        )
        frase = f"Mando {cosa} {chi}al numero {telefono_leggibile(numero)}?"
        anteprima = f"A: {numero}\nTesto: {tronca(dati['testo'], 800) or '(nessuno)'}" + (
            f"\nImmagini ({len(lista)}): {nomi_allegati(lista)}" if lista else ""
        )
        if lista:
            frase += f" {'Immagini' if len(lista) > 1 else 'Immagine'}: {nomi_allegati(lista)}."
        attesa = await chiedi_conferma(ctx, "whatsapp", dati, frase, anteprima, "invia_whatsapp", id_conversazione)
        if attesa is not None:
            return attesa
    await _invia_whatsapp(dati, id_conversazione)
    registra_invio(f"WHATSAPP a={dati['numero']} immagini={len(dati['immagini'])}")
    return f"Messaggio WhatsApp inviato al numero {telefono_leggibile(dati['numero'])}" + (
        f" con {len(dati['immagini'])} immagini." if dati["immagini"] else "."
    )
