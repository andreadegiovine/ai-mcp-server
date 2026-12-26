"""Invii verso l'esterno (email, WhatsApp, GitHub): conferma obbligatoria, allegati, registro."""

import asyncio
import mimetypes
import re
import secrets
import time
from pathlib import Path
from urllib.parse import urlparse

from mcp.server.fastmcp import Context

from nucleo.avanzamento import avanza
from nucleo.configurazione import DATA_DIR, ELICITATION_TIMEOUT, env_int, logger
from nucleo.manutenzione import scrivi_registro
from nucleo.rete import controlla_url, http_get
from nucleo.server import UserError, client_supporta_moduli
from nucleo.utilita import now
from nucleo.workspace import cartella_lavoro, percorso_workspace

ALLEGATI_MAX_MB = env_int("ALLEGATI_MAX_MB", 20)


def registra_invio(testo: str) -> None:
    scrivi_registro(DATA_DIR / "invii.log", f"{now().isoformat(timespec='seconds')} {testo}")


_IN_ATTESA: dict[str, dict] = {}
ATTESA_SECONDI = 900
# tempo minimo tra la domanda di conferma e il sì: sotto, l'utente non può aver letto o ascoltato la domanda
CONFERMA_MIN_SECONDI = env_int("CONFERMA_MIN_SECONDI", 4)


def crea_attesa(tipo: str, dati: dict, conversazione: str | None = None, *, confermata: bool = False) -> str:
    """Codice per completare l'operazione dopo il sì. 'confermata': il sì c'è già stato (invio da ripetere)."""
    adesso = time.time()
    for k in [k for k, v in _IN_ATTESA.items() if v["scade"] < adesso]:
        _IN_ATTESA.pop(k, None)
    codice = secrets.token_hex(3).upper()
    _IN_ATTESA[codice] = {
        "tipo": tipo,
        "dati": dati,
        "scade": adesso + ATTESA_SECONDI,
        "valida_da": 0.0 if confermata else time.monotonic() + CONFERMA_MIN_SECONDI,
        "conversazione": (conversazione or "").strip(),
    }
    return codice


def prendi_attesa(codice: str, tipo: str, conversazione: str | None = None) -> dict:
    """Consuma il codice. Se è nato in una conversazione, vale solo in quella (stesso id_conversazione)."""
    chiave = codice.strip().upper()
    voce = _IN_ATTESA.get(chiave)
    if not voce or voce["tipo"] != tipo or voce["scade"] < time.time():
        raise UserError(
            "Codice di conferma non valido, già usato o scaduto: prepara di nuovo l'invio e chiedi conferma all'utente."
        )
    if voce["conversazione"] and voce["conversazione"] != (conversazione or "").strip():
        raise UserError(
            "Il codice di conferma appartiene a un'altra conversazione: usalo con lo stesso id_conversazione "
            "della richiesta, oppure prepara di nuovo l'operazione."
        )
    if time.monotonic() < voce["valida_da"]:
        voce["valida_da"] = time.monotonic() + CONFERMA_MIN_SECONDI
        raise UserError(
            "Operazione NON eseguita: il codice è stato usato subito dopo la domanda, senza aspettare la risposta. "
            "Fai la domanda di conferma all'utente, attendi il suo sì in un nuovo messaggio e solo allora "
            "richiama con lo stesso codice."
        )
    _IN_ATTESA.pop(chiave, None)
    return voce["dati"]


class InvioNonPartito(UserError):
    """L'invio non è avvenuto (di sicuro): si può ripetere senza rischiare un doppione."""


def invio_da_ripetere(
    errore: Exception, tipo: str, dati: dict, nome_tool: str, conversazione: str | None = None
) -> UserError:
    """Errore da mostrare quando un invio già confermato non è partito, con il codice per ripeterlo."""
    codice = crea_attesa(tipo, dati, conversazione, confermata=True)
    altri = f" e id_conversazione='{conversazione.strip()}'" if (conversazione or "").strip() else ""
    return UserError(
        f"{errore}\nL'utente ha già confermato: per riprovare lo stesso invio, senza chiedere di nuovo, richiama "
        f"{nome_tool} con codice_conferma='{codice}'{altri} (vale {ATTESA_SECONDI // 60} minuti)."
    )


def nomi_allegati(allegati: list[str]) -> str:
    """I nomi degli allegati, per la domanda di conferma ('foto.jpg, contratto.pdf e altri 2')."""
    nomi = [Path(urlparse(a).path if a.startswith(("http://", "https://")) else a).name or "allegato" for a in allegati]
    mostrati = ", ".join(n[:60] for n in nomi[:4])
    return mostrati + (f" e altri {len(nomi) - 4}" if len(nomi) > 4 else "")


async def conferma_interattiva(ctx: Context | None, messaggio: str) -> bool | None:
    """Chiede conferma con un modulo (elicitation). None = modulo non disponibile."""
    if not client_supporta_moduli(ctx):
        return None
    from pydantic import Field, create_model

    modello = create_model("Conferma", conferma=(bool, Field(title="Confermi l'invio?")))
    avanza("Attendo la conferma dell'utente")
    try:
        esito = await asyncio.wait_for(ctx.elicit(messaggio, modello), ELICITATION_TIMEOUT)
    except TimeoutError:
        return False
    except Exception as e:
        logger.warning(f"Conferma con modulo non riuscita, uso la conferma in chat: {e}")
        return None
    return esito.action == "accept" and bool(getattr(esito.data, "conferma", False))


async def chiedi_conferma(
    ctx: Context | None,
    tipo: str,
    dati: dict,
    frase: str,
    anteprima: str,
    nome_tool: str,
    conversazione: str | None = None,
) -> str | None:
    """None = confermato (procedi con l'invio); altrimenti il testo da restituire al modello."""
    esito = await conferma_interattiva(ctx, f"{frase}\n\n{anteprima}")
    if esito is True:
        return None
    if esito is False:
        return "L'utente non ha confermato: operazione annullata."
    codice = crea_attesa(tipo, dati, conversazione)
    altri = f" e id_conversazione='{conversazione.strip()}'" if (conversazione or "").strip() else ""
    return (
        "Operazione NON ancora eseguita: serve la conferma esplicita dell'utente.\n"
        f"Frase da dire, in italiano (usala così com'è):\n{frase}\n\n"
        f"Anteprima (per te, non leggerla tutta):\n{anteprima}\n\n"
        f"Solo se l'utente conferma (es. 'sì', 'ok', 'manda'), richiama {nome_tool} con "
        f"codice_conferma='{codice}'{altri} e nessun altro parametro. "
        "Se rifiuta o chiede modifiche, non usare il codice. "
        f"Non dire il codice all'utente. Il codice vale una sola volta e scade tra {ATTESA_SECONDI // 60} minuti."
    )


def controlla_allegati(allegati: list[str], id_conversazione: str | None) -> list[str]:
    """Verifica gli allegati: gli URL restano tali, i file locali diventano percorsi assoluti nella cartella
    della conversazione (l'ID serve solo se ci sono file locali)."""
    puliti = []
    base = None
    for a in allegati[:10]:
        a = str(a).strip()
        if not a:
            continue
        if a.startswith(("http://", "https://")):
            controlla_url(a)
        else:
            base = base or cartella_lavoro(id_conversazione)
            p = percorso_workspace(a, base)
            if not p.is_file():
                raise UserError(f"Allegato non trovato nel workspace: {a}")
            a = str(p)
        puliti.append(a)
    return puliti


def carica_allegato(sorgente: str, max_bytes: int) -> tuple[bytes, str, str]:
    """Ritorna (contenuto, nome_file, mime) di un URL o di un file del workspace."""
    if sorgente.startswith(("http://", "https://")):
        dati, headers, finale = http_get(sorgente, max_bytes=max_bytes, timeout=20)
        nome = Path(urlparse(finale).path).name or "allegato"
        mime = (headers.get("Content-Type") or headers.get("content-type") or "").split(";")[0].strip()
    else:
        p = percorso_workspace(sorgente)
        if p.stat().st_size > max_bytes:
            raise UserError(f"Allegato troppo grande: {sorgente}")
        dati, nome, mime = p.read_bytes(), p.name, ""
    if not mime or mime == "application/octet-stream":
        mime = mimetypes.guess_type(nome)[0] or "application/octet-stream"
    if "." not in nome:
        nome += mimetypes.guess_extension(mime) or ""
    return dati, nome, mime


def lista_testi(valore: list[str] | str | None) -> list[str]:
    if not valore:
        return []
    if isinstance(valore, list):
        return [str(v) for v in valore]
    return [v for v in re.split(r"[\s,]+", str(valore)) if v]
