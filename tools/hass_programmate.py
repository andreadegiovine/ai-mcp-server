"""Strumento: azioni di Home Assistant programmate a un orario (es. 'spegni la caldaia alle 23').

Valgono le stesse regole di hass_esegui_servizio: domini e servizi consentiti, entità bloccate e conferma
dell'utente per serrature, allarmi, garage e cancelli (chiesta quando l'azione viene programmata). Le regole
vengono ricontrollate anche al momento dell'esecuzione. Le azioni restano programmate dopo un riavvio.
"""

import asyncio
import contextlib
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from mcp.server.fastmcp import Context

from nucleo import echo_bridge
from nucleo.configurazione import DATA_DIR, TZ, logger
from nucleo.invii import chiedi_conferma, prendi_attesa
from nucleo.server import FUNZIONALITA, UserError, tool
from nucleo.utilita import JsonStore, fmt_dt, now, parse_data_ora, parse_durata
from nucleo.workspace import IdConversazioneFacoltativo
from tools.home_assistant import (
    _DOMINI_SENZA_ENTITA,
    EntitaInesistente,
    HassNonRaggiungibile,
    _controlla_entita,
    _controlla_servizio,
    _estrai_entita,
    azione_vocale,
    client_hass,
    dati_visibili,
)

MAX_GIORNI = 31
MAX_AZIONI = 50
RITARDO_MAX = 3600  # secondi di ritardo oltre i quali un'azione non si esegue più (server spento all'orario)
RITARDO_MAX_SENSIBILI = 300  # lo stesso per le azioni che hanno chiesto conferma (serrature, garage, cancelli)
ATTESE_TENTATIVI = (10, 20, 30, 60, 90, 90)  # secondi tra un tentativo e l'altro se Home Assistant non risponde


def quando_da_testo(quando: str) -> datetime:
    """'tra 20 minuti', 'alle 22:30', 'domani 7:00', '2026-12-24 18:00' -> datetime futuro."""
    t = (quando or "").strip()
    if not t:
        raise UserError("Indica quando eseguire l'azione (es. 'alle 23', 'tra 30 minuti', 'domani 7:00').")
    secondi = None
    m = re.match(r"^(?:tra|fra)\s+(.+)$", t, re.I)
    if m:
        with contextlib.suppress(UserError):  # non è solo una durata, es. 'tra 3 giorni alle 10'
            secondi = parse_durata(m.group(1))
    if secondi is not None:
        # in UTC: 'tra 2 ore' resta di 2 ore anche se nel frattempo cambia l'ora legale
        dt = (datetime.now(UTC) + timedelta(seconds=secondi)).astimezone(TZ)
    else:
        dt, ha_ora = parse_data_ora(t, futuro=True)
        if not ha_ora:
            raise UserError("Indica anche l'ora (es. 'domani alle 7:00').")
    if dt <= now() + timedelta(seconds=5):
        raise UserError(f"L'orario indicato ({fmt_dt(dt)}) è già passato.")
    if dt > now() + timedelta(days=MAX_GIORNI):
        raise UserError(f"Si possono programmare azioni al massimo a {MAX_GIORNI} giorni.")
    return dt


class GestoreProgrammate:
    def __init__(self) -> None:
        self.archivio = JsonStore(DATA_DIR / "azioni_programmate.json", [])
        self._attese: dict[str, asyncio.Task] = {}

    def voci(self) -> list[dict]:
        voci = self.archivio.load()
        # una voce rovinata (file modificato a mano) non deve bloccare le altre né l'avvio del server
        return [v for v in voci if isinstance(v, dict) and {"id", "quando", "dominio", "servizio"} <= v.keys()]

    def avvia(self) -> None:
        """Riprende le azioni salvate (chiamata all'avvio del server)."""
        for v in self.voci():
            if v.get("stato") == "programmata":
                self._pianifica(v)

    def ferma(self) -> None:
        for t in self._attese.values():
            t.cancel()
        self._attese.clear()

    def aggiungi(self, voce: dict) -> dict:
        voci = self.voci()
        if sum(v.get("stato") == "programmata" for v in voci) >= MAX_AZIONI:
            raise UserError(f"Ci sono già {MAX_AZIONI} azioni programmate: annullane qualcuna.")
        voce = {"id": secrets.token_hex(3), "stato": "programmata", **voce}
        # restano in archivio le ultime 20 già eseguite o annullate
        concluse = [v for v in voci if v.get("stato") != "programmata"][-20:]
        self.archivio.save([v for v in voci if v.get("stato") == "programmata"] + concluse + [voce])
        self._pianifica(voce)
        return voce

    def annulla(self, id_voce: str) -> dict | None:
        voci = self.voci()
        for v in voci:
            if v["id"] == id_voce.strip() and v.get("stato") == "programmata":
                v["stato"] = "annullata"
                self.archivio.save(voci)
                t = self._attese.pop(v["id"], None)
                if t:
                    t.cancel()
                return v
        return None

    def _aggiorna(self, id_voce: str, **campi) -> None:
        voci = self.voci()
        for v in voci:
            if v["id"] == id_voce:
                v.update(campi)
        self.archivio.save(voci)

    def _pianifica(self, voce: dict) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # nessun event loop (es. --check): verranno riprese all'avvio
        self._attese[voce["id"]] = loop.create_task(self._attendi(voce))

    async def _attendi(self, voce: dict) -> None:
        try:
            quando = datetime.fromisoformat(voce["quando"])
            # a tratti di un minuto: un'attesa unica slitta se il container viene sospeso o l'orologio corretto
            while (mancano := (quando - now()).total_seconds()) > 0:
                await asyncio.sleep(min(mancano, 60))
            # server spento all'orario previsto: in ritardo solo di poco, soprattutto per serrature e garage
            if -mancano > (RITARDO_MAX_SENSIBILI if voce.get("confermata") else RITARDO_MAX):
                self._aggiorna(voce["id"], stato="saltata", esito="server non attivo all'orario previsto")
                await avvisa_non_eseguita(voce, "il server non era attivo all'orario previsto")
                return
            esito = await self._esegui_con_tentativi(voce)
            self._aggiorna(voce["id"], stato="eseguita", esito=esito)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"[hass] azione programmata {voce['id']} non riuscita: {e}")
            self._aggiorna(voce["id"], stato="errore", esito=str(e)[:300])
            motivo = "Home Assistant non risponde" if isinstance(e, HassNonRaggiungibile) else str(e)[:150]
            await avvisa_non_eseguita(voce, motivo)
        finally:
            self._attese.pop(voce["id"], None)

    async def _esegui_con_tentativi(self, voce: dict) -> str:
        """Riprova finché Home Assistant è spento o in avvio (fino a 5 minuti); gli altri errori sono definitivi."""
        for attesa in ATTESE_TENTATIVI:
            try:
                return await esegui_programmata(voce)
            except (HassNonRaggiungibile, EntitaInesistente) as e:
                logger.warning(f"[hass] azione programmata {voce['id']}: {e} Riprovo tra {attesa} s.")
                await asyncio.sleep(attesa)
        return await esegui_programmata(voce)


PROGRAMMATE = GestoreProgrammate()


async def avvisa_non_eseguita(voce: dict, motivo: str) -> None:
    """Dice all'utente che un'azione programmata non è stata eseguita: sul telefono o, se non si può, sull'Echo."""
    from tools import hass_extra

    testo = f"Azione programmata non eseguita: {_azione(voce)}. Motivo: {motivo.rstrip('.')}."
    try:
        if FUNZIONALITA.get("notifica_telefono"):
            await hass_extra.invia_notifica(testo, "Casa")
            return
    except Exception as e:
        logger.info(f"[hass] avviso sul telefono non riuscito: {e}")
    await echo_bridge.annuncia(testo)


async def esegui_programmata(voce: dict) -> str:
    """Esegue l'azione ricontrollando le regole di sicurezza attuali."""
    h = client_hass()
    from tools import home_assistant as ha

    if ha.HASS_READ_ONLY:
        raise UserError("Home Assistant è ora in sola lettura: azione non eseguita.")
    dominio, servizio = _controlla_servizio(voce["dominio"], voce["servizio"])
    ids, dati = _estrai_entita(voce["entity_id"], voce.get("dati"))
    sensibili = await _controlla_entita(h, dominio, ids, servizio, dati)
    if sensibili and not voce.get("confermata"):
        raise UserError(f"Azione su {', '.join(sensibili)} non confermata dall'utente: non eseguita.")
    if ids:
        dati["entity_id"] = ids if len(ids) > 1 else ids[0]
    h.registra_audit(
        f"PROGRAMMATA {voce['id']} {dominio}.{servizio} {json.dumps(dati_visibili(dati), ensure_ascii=False)} "
        f"confermato={bool(voce.get('confermata'))}"
    )
    await asyncio.to_thread(h.chiama_servizio, dominio, servizio, dati)
    logger.info(f"[hass] eseguita l'azione programmata {voce['id']}: {dominio}.{servizio} {ids}")
    return f"eseguita alle {now().strftime('%H:%M')}"


def _azione(v: dict) -> str:
    verbo = azione_vocale(v["dominio"], v["servizio"])
    return f"{verbo} {v['entity_id'] or (v['servizio'] if v['dominio'] == 'script' else v['dominio'])}"


def _descrizione(v: dict) -> str:
    testo = f"[{v['id']}] {fmt_dt(datetime.fromisoformat(v['quando']))}: {_azione(v)}"
    if v.get("dati"):
        testo += f" {json.dumps(dati_visibili(v['dati']), ensure_ascii=False)}"
    if v.get("stato", "programmata") != "programmata":
        testo += f" — {v['stato']}" + (f" ({v['esito']})" if v.get("esito") else "")
    return testo


@tool(
    "hass_programma",
    title="Azioni programmate della casa",
    description=(
        "Programma un'azione di Home Assistant a un orario (es. 'spegni la caldaia alle 23', 'chiudi le "
        "tapparelle tra mezz'ora'). azione='programma': dominio, servizio, entity_id e dati come in "
        "hass_esegui_servizio, più 'quando' ('alle 23:00', 'tra 30 minuti', 'domani 7:00'). azione='lista' "
        "mostra le azioni programmate e le ultime eseguite; azione='annulla' con l'id. Per serrature, allarmi, "
        "garage e cancelli serve la conferma dell'utente: la prima chiamata restituisce la domanda; dopo il sì "
        "richiama con il codice_conferma ricevuto."
    ),
    group="hass",
    annunci=[
        "Programmo l'azione…",
        "Imposto l'azione all'orario…",
        "Controllo le azioni programmate…",
        "Pianifico il comando…",
    ],
)
async def hass_programma(
    azione: Literal["programma", "lista", "annulla"] = "programma",
    dominio: str = "",
    servizio: str = "",
    entity_id: str = "",
    dati: dict[str, Any] | None = None,
    quando: str = "",
    id: str = "",
    codice_conferma: str = "",
    id_conversazione: IdConversazioneFacoltativo = None,
    ctx: Context | None = None,
) -> str:
    h = client_hass()
    if azione == "lista":
        voci = PROGRAMMATE.voci()
        attive = sorted((v for v in voci if v.get("stato") == "programmata"), key=lambda v: v["quando"])
        concluse = [v for v in voci if v.get("stato") != "programmata"][-5:]
        righe = [f"Azioni programmate: {len(attive)}"] + [_descrizione(v) for v in attive]
        if concluse:
            righe += ["Ultime concluse:"] + [_descrizione(v) for v in concluse]
        return "\n".join(righe)
    if azione == "annulla":
        v = PROGRAMMATE.annulla(id)
        if v is None:
            raise UserError(f"Nessuna azione programmata con id '{id}' (vedi azione='lista').")
        return f"Annullata: {_descrizione({**v, 'stato': 'programmata'})}"

    from tools import home_assistant as ha

    if ha.HASS_READ_ONLY:
        raise UserError("Home Assistant è configurato in sola lettura (HASS_READ_ONLY=true).")
    confermata = False
    if codice_conferma.strip():
        richiesta = prendi_attesa(codice_conferma, "hass_programma", id_conversazione)
        dominio, servizio, entity_id = richiesta["dominio"], richiesta["servizio"], richiesta["entity_id"]
        dati, quando_dt = richiesta["dati"], datetime.fromisoformat(richiesta["quando"])
        if quando_dt <= now():
            raise UserError("L'orario confermato è già passato: programma di nuovo l'azione.")
        confermata = True
    else:
        quando_dt = quando_da_testo(quando)
    dominio, servizio = _controlla_servizio(dominio, servizio)
    ids, dati = _estrai_entita(entity_id, dati)
    servizi = await asyncio.to_thread(h.servizi)
    if dominio not in servizi or servizio not in servizi[dominio]:
        raise UserError(f"Servizio {dominio}.{servizio} inesistente.")
    if not ids and dominio not in _DOMINI_SENZA_ENTITA:
        raise UserError("Specifica entity_id (usa hass_cerca_entita per trovarlo).")
    sensibili = await _controlla_entita(h, dominio, ids, servizio, dati)
    voce = {
        "dominio": dominio,
        "servizio": servizio,
        "entity_id": ",".join(ids),
        "dati": dati,
        "quando": quando_dt.isoformat(timespec="seconds"),
    }
    if sensibili and not confermata:
        stati = {e["entity_id"]: e for e in await asyncio.to_thread(h.stati)}
        nomi = [(stati.get(i, {}).get("attributes") or {}).get("friendly_name") or i for i in sensibili]
        frase = f"Confermi: {fmt_dt(quando_dt)} {azione_vocale(dominio, servizio)} {', '.join(nomi)}?"
        attesa = await chiedi_conferma(
            ctx,
            "hass_programma",
            voce,
            frase,
            _descrizione({**voce, "id": "nuova"}),
            "hass_programma",
            id_conversazione,
        )
        if attesa is not None:
            return attesa
        confermata = True
    voce = PROGRAMMATE.aggiungi({**voce, "confermata": confermata})
    h.registra_audit(f"PROGRAMMATA {voce['id']} per {voce['quando']} {dominio}.{servizio} {voce['entity_id']}")
    return f"Programmata: {_descrizione(voce)}"
