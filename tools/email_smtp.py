"""Strumento: invio di email via SMTP, con conferma obbligatoria."""

import asyncio
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from mcp.server.fastmcp import Context

from nucleo.avanzamento import avanza
from nucleo.configurazione import env_bool, env_int, env_str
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
from tools.rubrica import risolvi_destinatario

SMTP_HOST = env_str("SMTP_HOST")
SMTP_PORT = env_int("SMTP_PORT", 587)
SMTP_USER = env_str("SMTP_USER")
SMTP_PASSWORD = env_str("SMTP_PASSWORD")
SMTP_FROM = env_str("SMTP_FROM") or SMTP_USER
SMTP_NOME = env_str("SMTP_NOME", "Assistente")
SMTP_STARTTLS = env_bool("SMTP_STARTTLS", True)
FUNZIONALITA["email"] = env_bool("ENABLE_EMAIL", True) and bool(SMTP_HOST and SMTP_FROM)


# --- Email --------------------------------------------------------------------
def _invia_email_sync(dati: dict) -> None:
    msg = EmailMessage()
    msg["From"] = formataddr((SMTP_NOME, SMTP_FROM))
    msg["To"] = dati["a"]
    msg["Subject"] = dati["oggetto"]
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid()
    msg.set_content(dati["testo"])
    residuo = ALLEGATI_MAX_MB * 1024 * 1024
    for i, sorgente in enumerate(dati["allegati"], 1):
        avanza(f"Preparo l'allegato {i} di {len(dati['allegati'])}", i, len(dati["allegati"]))
        try:
            contenuto, nome, mime = carica_allegato(sorgente, residuo)
        except Exception as e:
            raise InvioNonPartito(f"Email non inviata: allegato non disponibile ({e}).") from e
        residuo -= len(contenuto)
        principale, _, secondario = mime.partition("/")
        msg.add_attachment(contenuto, maintype=principale, subtype=secondario or "octet-stream", filename=nome)
    avanza("Mi collego al server di posta")
    in_consegna = False  # da qui un errore di rete non dice se il server l'ha già accettata
    try:
        if SMTP_PORT == 465:
            server = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30, context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30)
            if SMTP_STARTTLS:
                server.starttls(context=ssl.create_default_context())
        with server:
            if SMTP_USER:
                server.login(SMTP_USER, SMTP_PASSWORD)
            avanza("Invio dell'email")
            in_consegna = True
            server.send_message(msg)
    except smtplib.SMTPAuthenticationError:
        raise InvioNonPartito(
            "Credenziali SMTP rifiutate. Con Gmail serve una 'password per le app' (account con verifica in "
            "due passaggi)."
        )
    except smtplib.SMTPRecipientsRefused:
        raise UserError(f"Il server di posta ha rifiutato il destinatario {dati['a']}.")
    except (smtplib.SMTPException, OSError) as e:
        rifiutata = isinstance(e, smtplib.SMTPResponseException)
        if in_consegna and not rifiutata:
            raise UserError(
                f"Il collegamento si è interrotto durante l'invio ({type(e).__name__}): l'email potrebbe essere "
                "partita. Fai controllare la posta inviata prima di riprovare."
            )
        raise InvioNonPartito(f"Invio email non riuscito: {type(e).__name__}: {e}")


@tool(
    "invia_email",
    title="Invia email",
    description=(
        "Invia un'email (testo semplice, con eventuali allegati). destinatario: 'io' per l'utente stesso "
        "(es. 'mandamela per email'), il nome di un contatto della rubrica (es. 'amministratore condominio') "
        "oppure un indirizzo email. Se il recapito non è in rubrica lo strumento ti dice cosa chiedere "
        "all'utente e di salvarlo con rubrica (azione='salva'). L'invio richiede SEMPRE la conferma "
        "dell'utente: la prima "
        "chiamata prepara l'email e ti restituisce la domanda di conferma; solo dopo il sì dell'utente "
        "richiami lo strumento con il codice_conferma ricevuto. allegati: URL di immagini/file o percorsi "
        "del workspace "
        "(con id_conversazione, relativi alla cartella della conversazione)."
    ),
    group="email",
    destructive=True,
    annunci=[
        "Preparo l'email…",
        "Compongo l'email…",
        "Preparo l'invio…",
        "Scrivo l'email…",
        "Scrivo il contenuto dell'email…",
    ],
    avanzamento="Preparo l'email…",
)
async def invia_email(
    destinatario: str = "io",
    oggetto: str = "",
    testo: str = "",
    allegati: list[str] | str | None = None,
    codice_conferma: str = "",
    id_conversazione: IdConversazioneFacoltativo = None,
    ctx: Context | None = None,
) -> str:
    if codice_conferma.strip():
        dati = prendi_attesa(codice_conferma, "email", id_conversazione)
    else:
        if not testo.strip():
            raise UserError("Il testo dell'email è vuoto.")
        indirizzo, chiave, messaggio = await asyncio.to_thread(risolvi_destinatario, destinatario, "email")
        if not indirizzo:
            return messaggio
        dati = {
            "a": indirizzo,
            "chiave": chiave,
            "oggetto": (oggetto.strip() or "Messaggio dal tuo assistente")[:200],
            "testo": testo.strip(),
            "allegati": await asyncio.to_thread(controlla_allegati, lista_testi(allegati), id_conversazione),
        }
        frase = (
            f"Mando la mail a {indirizzo}?"
            if chiave in ("io", indirizzo)
            else f"Mando la mail a {chiave} all'indirizzo {indirizzo}?"
        )
        anteprima = f"A: {indirizzo}\nOggetto: {dati['oggetto']}\nTesto:\n{tronca(dati['testo'], 1500)}" + (
            f"\nAllegati ({len(dati['allegati'])}): {nomi_allegati(dati['allegati'])}" if dati["allegati"] else ""
        )
        if dati["allegati"]:
            frase += f" In allegato: {nomi_allegati(dati['allegati'])}."
        attesa = await chiedi_conferma(ctx, "email", dati, frase, anteprima, "invia_email", id_conversazione)
        if attesa is not None:
            return attesa
    try:
        await asyncio.to_thread(_invia_email_sync, dati)
    except InvioNonPartito as e:
        raise invio_da_ripetere(e, "email", dati, "invia_email", id_conversazione) from e
    registra_invio(f"EMAIL a={dati['a']} oggetto={dati['oggetto']!r} allegati={len(dati['allegati'])}")
    return f"Email inviata a {dati['a']} con oggetto '{dati['oggetto']}'" + (
        f" e {len(dati['allegati'])} allegati." if dati["allegati"] else "."
    )
