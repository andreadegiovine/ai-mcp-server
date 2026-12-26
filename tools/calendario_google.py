"""Strumenti: Google Calendar (eventi: elenco, creazione, modifica, eliminazione)."""

import asyncio
import re
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import Context

from nucleo import ricorrenze
from nucleo.configurazione import DATA_DIR, TZ, TZ_NAME, env_bool, env_lista, env_str
from nucleo.invii import chiedi_conferma, prendi_attesa, registra_invio
from nucleo.server import FUNZIONALITA, UserError, tool
from nucleo.utilita import GIORNI_BREVI, fmt_dt, now, parse_data_ora, solo_ora, tronca
from nucleo.workspace import IdConversazioneFacoltativo

GOOGLE_SA_FILE = env_str("GOOGLE_SERVICE_ACCOUNT_FILE")
GOOGLE_TOKEN_FILE = env_str("GOOGLE_OAUTH_TOKEN_FILE", str(DATA_DIR / "google_token.json"))
GOOGLE_CALENDAR_IDS = env_lista("GOOGLE_CALENDAR_IDS", "primary")
GOOGLE_DELEGATED_USER = env_str("GOOGLE_DELEGATED_USER")
GOOGLE_SCOPES = ["https://www.googleapis.com/auth/calendar"]

FUNZIONALITA["calendar"] = env_bool("ENABLE_CALENDAR", True) and (
    bool(GOOGLE_SA_FILE and Path(GOOGLE_SA_FILE).is_file()) or Path(GOOGLE_TOKEN_FILE).is_file()
)


class GoogleCalendar:
    def __init__(self) -> None:
        self._svc = None
        self._lock = threading.Lock()  # le chiamate httplib2 non sono thread-safe

    def _crea_servizio(self):
        try:
            from google.auth.transport.requests import Request
            from googleapiclient.discovery import build
        except ImportError:
            raise UserError("Installa google-api-python-client e google-auth per usare il calendario.")
        if GOOGLE_SA_FILE and Path(GOOGLE_SA_FILE).is_file():
            from google.oauth2 import service_account

            creds = service_account.Credentials.from_service_account_file(GOOGLE_SA_FILE, scopes=GOOGLE_SCOPES)
            if GOOGLE_DELEGATED_USER:
                creds = creds.with_subject(GOOGLE_DELEGATED_USER)
        elif Path(GOOGLE_TOKEN_FILE).is_file():
            from google.oauth2.credentials import Credentials

            creds = Credentials.from_authorized_user_file(GOOGLE_TOKEN_FILE, GOOGLE_SCOPES)
            if not creds.valid and creds.refresh_token:
                creds.refresh(Request())
                Path(GOOGLE_TOKEN_FILE).write_text(creds.to_json(), encoding="utf-8")
        else:
            raise UserError("Google Calendar non configurato (GOOGLE_SERVICE_ACCOUNT_FILE o GOOGLE_OAUTH_TOKEN_FILE).")
        return build("calendar", "v3", credentials=creds, cache_discovery=False)

    def esegui(self, fn):
        """Esegue fn(service).execute() in modo thread-safe, traducendo gli errori."""
        with self._lock:
            if self._svc is None:
                self._svc = self._crea_servizio()
            try:
                return fn(self._svc).execute()
            except UserError:
                raise
            except Exception as e:
                stato = getattr(getattr(e, "resp", None), "status", None)
                if stato == 404:
                    raise UserError(
                        "Calendario o evento non trovato (controlla l'ID e la condivisione col service account)."
                    )
                if stato in (401, 403):
                    raise UserError(f"Accesso negato a Google Calendar: {e}")
                raise


CALENDARIO = GoogleCalendar()


def _cal_id(calendario: str) -> str:
    c = (calendario or "").strip()
    return c or GOOGLE_CALENDAR_IDS[0]


def _evento_dt(campo: dict) -> tuple[datetime, bool]:
    if campo.get("dateTime"):
        return datetime.fromisoformat(campo["dateTime"].replace("Z", "+00:00")).astimezone(TZ), False
    d = date.fromisoformat(campo["date"])
    return datetime(d.year, d.month, d.day, tzinfo=TZ), True


def _formatta_evento(ev: dict, cal: str) -> str:
    inizio, intero = _evento_dt(ev["start"])
    fine, _ = _evento_dt(ev["end"])
    if intero:
        giorni = (fine - inizio).days
        quando = f"{GIORNI_BREVI[inizio.weekday()]} {inizio:%d/%m/%Y} (tutto il giorno" + (
            f", {giorni} giorni)" if giorni > 1 else ")"
        )
    else:
        quando = f"{GIORNI_BREVI[inizio.weekday()]} {inizio:%d/%m/%Y %H:%M}–" + (
            f"{fine:%H:%M}" if fine.date() == inizio.date() else f"{fine:%d/%m %H:%M}"
        )
    riga = f"- {quando} · {ev.get('summary', '(senza titolo)')}"
    if ev.get("recurrence"):
        riga += f" · si ripete {ricorrenze.descrivi(ev['recurrence'])}"
    if ev.get("location"):
        riga += f" · luogo: {ev['location']}"
    if ev.get("description"):
        riga += f"\n    {tronca(re.sub(r'<[^>]+>', ' ', ev['description']).strip(), 200)}"
    riga += f"\n    [id: {ev['id']} · calendario: {cal}"
    if ev.get("recurringEventId"):  # l'id vale solo per questa data; quello della serie per tutte
        riga += f" · evento ricorrente, id di tutta la serie: {ev['recurringEventId']}"
    riga += "]"
    return riga


@tool(
    "calendario_eventi",
    title="Eventi del calendario",
    description=(
        "Elenca gli eventi del Google Calendar in un intervallo. Senza date mostra i prossimi 'giorni' (default 7). "
        "'da'/'a' accettano 'oggi', 'domani', '18/11/2026', '2026-11-18 15:00'. 'cerca' filtra per testo. "
        "Con elenca_calendari=true restituisce invece i calendari accessibili con il loro ID (per 'calendario')."
    ),
    group="calendar",
    read_only=True,
    annunci=[
        "Controllo il calendario…",
        "Leggo gli eventi…",
        "Vedo cosa c'è in agenda…",
        "Consulto il calendario…",
        "Controllo cosa è in programma…",
    ],
    avanzamento="Consulto il calendario…",
)
async def calendario_eventi(
    da: str = "",
    a: str = "",
    giorni: int = 7,
    cerca: str = "",
    calendario: str = "",
    elenca_calendari: bool = False,
    ctx: Context | None = None,
) -> str:
    if elenca_calendari:
        return await _elenco_calendari()
    inizio = parse_data_ora(da)[0] if da.strip() else now()
    if a.strip():
        fine, ha_ora = parse_data_ora(a)
        if not ha_ora:
            fine += timedelta(days=1)
    else:
        if da.strip() and not parse_data_ora(da)[1]:
            inizio = inizio.replace(hour=0, minute=0)
        fine = inizio + timedelta(days=max(1, min(int(giorni or 7), 366)))
    cals = [calendario.strip()] if calendario.strip() else GOOGLE_CALENDAR_IDS
    tutti = []
    errori = []
    for cal in cals:
        try:
            params = dict(
                calendarId=cal,
                timeMin=inizio.isoformat(),
                timeMax=fine.isoformat(),
                singleEvents=True,
                orderBy="startTime",
                maxResults=100,
            )
            if cerca.strip():
                params["q"] = cerca.strip()
            res = await asyncio.to_thread(CALENDARIO.esegui, lambda s, p=params: s.events().list(**p))
            for ev in res.get("items", []):
                if ev.get("status") != "cancelled":
                    tutti.append((_evento_dt(ev["start"])[0], ev, cal))
        except UserError as e:
            errori.append(f"{cal}: {e}")
    tutti.sort(key=lambda x: x[0])
    intest = f"Eventi dal {fmt_dt(inizio)} al {fmt_dt(fine)}" + (f" con '{cerca}'" if cerca else "")
    if not tutti:
        return intest + ": nessun evento." + (("\nErrori: " + "; ".join(errori)) if errori else "")
    return (
        intest
        + f" ({len(tutti)}):\n"
        + "\n".join(_formatta_evento(ev, cal) for _, ev, cal in tutti)
        + (("\nErrori: " + "; ".join(errori)) if errori else "")
    )


def _campo_giorno(giorno: date) -> dict:
    return {"date": giorno.isoformat()}


def _campo_ora(quando: datetime) -> dict:
    return {"dateTime": quando.isoformat(), "timeZone": TZ_NAME}


def _fine_evento(fine: str, inizio: datetime) -> datetime:
    """Fine di un evento con orario; la sola ora si riferisce al giorno dell'inizio ('22:00' - '1:00' = notte dopo)."""
    if not solo_ora(fine):
        dt, ha_ora = parse_data_ora(fine)
        if not ha_ora:
            raise UserError("Indica anche l'ora di fine (o usa durata_minuti).")
    else:
        dt = parse_data_ora(fine, riferimento=inizio)[0]
        if dt.date() != inizio.date():
            dt = dt.replace(year=inizio.year, month=inizio.month, day=inizio.day)
        if dt <= inizio:
            # 'dalle 15 alle 4' è le 16; '04:00' e 'le 4 di notte' sono il giorno dopo
            nel_pomeriggio = dt + timedelta(hours=12)
            if (
                nel_pomeriggio > inizio
                and dt.hour < 12
                and re.fullmatch(r"(?:alle |le )?[1-9]\S*", fine.strip().lower())
            ):
                dt = nel_pomeriggio
            else:
                dt += timedelta(days=1)
    if dt <= inizio:
        raise UserError("La fine deve essere successiva all'inizio.")
    return dt


def _corpo_tempi(
    inizio: str, fine: str, durata_minuti: int, tutto_il_giorno: bool, ripeti: str = ""
) -> tuple[dict, dict, list[str]]:
    """Campi 'start' ed 'end' di Google Calendar e regola di ripetizione."""
    dt_i, ha_ora = parse_data_ora(inizio, futuro=True)  # 'alle 9' detto la sera è domani
    intero = tutto_il_giorno or not ha_ora
    regole = []
    if ripeti.strip() and ripeti.strip().lower() not in ricorrenze.NESSUNA:
        prima = dt_i
        regola, dt_i = ricorrenze.interpreta(ripeti, dt_i, intero)
        regole = [regola]
        if dt_i != prima and fine.strip() and not solo_ora(fine):
            raise UserError(
                f"L'inizio ({fmt_dt(prima)}) non è un giorno previsto dalla ripetizione '{ripeti}': indica come "
                "inizio la prima data giusta, oppure usa durata_minuti al posto di 'fine'."
            )
    if intero:
        d_f = parse_data_ora(fine)[0].date() if fine.strip() and not solo_ora(fine) else dt_i.date()
        if d_f < dt_i.date():
            raise UserError("La data di fine deve essere successiva all'inizio.")
        return _campo_giorno(dt_i.date()), _campo_giorno(d_f + timedelta(days=1)), regole
    dt_f = _fine_evento(fine, dt_i) if fine.strip() else dt_i + timedelta(minutes=max(1, int(durata_minuti or 60)))
    return _campo_ora(dt_i), _campo_ora(dt_f), regole


def _tempi_modificati(ev: dict, inizio: str, fine: str, durata_minuti: int, tutto_il_giorno: bool) -> dict:
    """Nuovi 'start' ed 'end': la parte non indicata (giorno, ora o durata) resta quella dell'evento."""
    vecchio_i, intero = _evento_dt(ev["start"])
    vecchio_f, _ = _evento_dt(ev["end"])
    nuovo_i, ha_ora = vecchio_i, not intero
    if inizio.strip():
        if solo_ora(inizio):  # 'alle 17': stesso giorno
            nuovo_i, ha_ora = parse_data_ora(inizio, riferimento=vecchio_i)[0], True
            nuovo_i = nuovo_i.replace(year=vecchio_i.year, month=vecchio_i.month, day=vecchio_i.day)
        else:
            nuovo_i, con_ora = parse_data_ora(inizio, futuro=True)
            if not con_ora and not intero:  # 'domani': stessa ora
                nuovo_i = nuovo_i.replace(hour=vecchio_i.hour, minute=vecchio_i.minute)
            ha_ora = con_ora or not intero
    elif intero and fine.strip() and (solo_ora(fine) or parse_data_ora(fine)[1]) and not tutto_il_giorno:
        raise UserError("L'evento dura tutto il giorno: per dargli un orario indica anche l'ora di inizio.")

    if tutto_il_giorno or not ha_ora:
        giorni = max(1, (vecchio_f.date() - vecchio_i.date()).days) if intero else 1
        ultimo = nuovo_i.date() + timedelta(days=giorni - 1)
        if fine.strip() and not solo_ora(fine):
            ultimo = parse_data_ora(fine)[0].date()
        if ultimo < nuovo_i.date():
            raise UserError("La data di fine deve essere successiva all'inizio.")
        start, end = _campo_giorno(nuovo_i.date()), _campo_giorno(ultimo + timedelta(days=1))
    else:
        if not fine.strip():
            nuovo_f = nuovo_i + (
                timedelta(minutes=max(1, int(durata_minuti or 60))) if intero else vecchio_f - vecchio_i
            )
        elif not solo_ora(fine) and not parse_data_ora(fine)[1] and not intero:  # solo il giorno: stessa ora
            giorno = parse_data_ora(fine)[0]
            nuovo_f = giorno.replace(hour=vecchio_f.hour, minute=vecchio_f.minute)
            if nuovo_f <= nuovo_i:
                raise UserError("La fine deve essere successiva all'inizio.")
        else:
            nuovo_f = _fine_evento(fine, nuovo_i)
        start, end = _campo_ora(nuovo_i), _campo_ora(nuovo_f)
    if intero != ("date" in start):  # passando da giornata intera a orario (o viceversa) il campo vecchio va tolto
        vuoto = {"date": None} if intero else {"dateTime": None, "timeZone": None}
        start, end = {**start, **vuoto}, {**end, **vuoto}
    return {"start": start, "end": end}


def _promemoria(minuti: int) -> dict:
    return {"useDefault": False, "overrides": [{"method": "popup", "minutes": max(0, int(minuti))}]}


async def _crea_evento(
    titolo: str,
    inizio: str,
    fine: str,
    durata_minuti: int,
    tutto_il_giorno: bool,
    descrizione: str,
    luogo: str,
    promemoria_minuti: int | None,
    calendario: str,
    ripeti: str = "",
) -> str:
    if not titolo.strip():
        raise UserError("Per creare un evento il titolo è obbligatorio.")
    if not inizio.strip():
        raise UserError("Per creare un evento indica l'inizio (es. 'domani 9:30').")
    start, end, regole = _corpo_tempi(inizio, fine, durata_minuti, tutto_il_giorno, ripeti)
    corpo: dict[str, Any] = {"summary": titolo.strip(), "start": start, "end": end}
    if regole:
        corpo["recurrence"] = regole
    if descrizione:
        corpo["description"] = descrizione
    if luogo:
        corpo["location"] = luogo
    if promemoria_minuti is not None:
        corpo["reminders"] = _promemoria(promemoria_minuti)
    cal = _cal_id(calendario)
    ev = await asyncio.to_thread(CALENDARIO.esegui, lambda s: s.events().insert(calendarId=cal, body=corpo))
    return (
        "Evento creato:\n"
        + _formatta_evento(ev, cal)
        + (f"\n    link: {ev.get('htmlLink')}" if ev.get("htmlLink") else "")
    )


async def _modifica_evento(
    event_id: str,
    titolo: str,
    inizio: str,
    fine: str,
    descrizione: str | None,
    luogo: str | None,
    promemoria_minuti: int | None,
    calendario: str,
    durata_minuti: int = 60,
    tutto_il_giorno: bool = False,
    ripeti: str = "",
) -> str:
    cal = _cal_id(calendario)
    patch: dict[str, Any] = {}
    if titolo.strip():
        patch["summary"] = titolo.strip()
    if descrizione is not None:
        patch["description"] = descrizione
    if luogo is not None:
        patch["location"] = luogo
    if promemoria_minuti is not None:
        patch["reminders"] = _promemoria(promemoria_minuti)
    if inizio.strip() or fine.strip() or tutto_il_giorno or ripeti.strip():
        ev = await asyncio.to_thread(CALENDARIO.esegui, lambda s: s.events().get(calendarId=cal, eventId=event_id))
        if inizio.strip() or fine.strip() or tutto_il_giorno:
            patch |= _tempi_modificati(ev, inizio, fine, durata_minuti, tutto_il_giorno)
        if ripeti.strip():
            if ev.get("recurringEventId"):
                raise UserError(
                    "Questa è una sola data di un evento ricorrente: per cambiare la ripetizione usa come event_id "
                    f"quello della serie, '{ev['recurringEventId']}'."
                )
            if ripeti.strip().lower() in ricorrenze.NESSUNA:
                patch["recurrence"] = []
            else:
                campo = patch.get("start") or ev["start"]
                da, intero = _evento_dt(campo)
                regola, prima = ricorrenze.interpreta(ripeti, da, intero)
                patch["recurrence"] = [regola]
                if prima != da:  # la prima data deve essere una di quelle previste
                    spostamento = {"start": campo, "end": patch.get("end") or ev["end"]}
                    patch |= _tempi_modificati(spostamento, prima.date().isoformat(), "", 60, False)
                elif not intero:
                    patch.setdefault("start", _campo_ora(da))  # con il fuso, che Google esige per le ripetizioni
                    patch.setdefault("end", _campo_ora(_evento_dt(ev["end"])[0]))
    if not patch:
        raise UserError("Nessuna modifica indicata.")
    ev = await asyncio.to_thread(
        CALENDARIO.esegui, lambda s: s.events().patch(calendarId=cal, eventId=event_id, body=patch)
    )
    return "Evento aggiornato:\n" + _formatta_evento(ev, cal)


@tool(
    "calendario_salva_evento",
    title="Salva evento nel calendario",
    description=(
        "Crea un evento nel Google Calendar o, con event_id (da calendario_eventi), ne modifica uno esistente. "
        "Per creare servono 'titolo' e 'inizio' (es. '2026-11-20 15:00' o 'domani 9:30'); 'fine' è facoltativa "
        "(altrimenti durata_minuti, default 60); se l'inizio non ha ora o tutto_il_giorno=true l'evento dura "
        "l'intera giornata. Per modificare indica solo i campi da cambiare: se cambi solo 'inizio' la durata resta "
        "quella originale. promemoria_minuti aggiunge una notifica (es. 30). ripeti rende l'evento ricorrente: "
        "'ogni giorno', 'ogni lunedì e giovedì', 'ogni 2 settimane', 'ogni mese', 'ogni anno', anche con "
        "'fino al 30/6/2027' o 'per 10 volte'; 'no' toglie la ripetizione."
    ),
    group="calendar",
    annunci=[
        "Annoto l'evento in agenda…",
        "Aggiorno il calendario…",
        "Scrivo l'evento sul calendario…",
        "Registro l'evento…",
        "Sistemo l'agenda…",
    ],
)
async def calendario_salva_evento(
    event_id: str = "",
    titolo: str = "",
    inizio: str = "",
    fine: str = "",
    durata_minuti: int = 60,
    tutto_il_giorno: bool = False,
    descrizione: str | None = None,
    luogo: str | None = None,
    promemoria_minuti: int | None = None,
    calendario: str = "",
    ripeti: str = "",
) -> str:
    if event_id.strip():
        return await _modifica_evento(
            event_id.strip(),
            titolo,
            inizio,
            fine,
            descrizione,
            luogo,
            promemoria_minuti,
            calendario,
            durata_minuti,
            tutto_il_giorno,
            ripeti,
        )
    return await _crea_evento(
        titolo,
        inizio,
        fine,
        durata_minuti,
        tutto_il_giorno,
        descrizione or "",
        luogo or "",
        promemoria_minuti,
        calendario,
        ripeti,
    )


@tool(
    "calendario_elimina_evento",
    title="Elimina evento dal calendario",
    description=(
        "Elimina un evento dal Google Calendar. Richiede SEMPRE la conferma dell'utente: la prima chiamata "
        "restituisce la domanda da fare; solo dopo il sì richiama con il codice_conferma ricevuto."
    ),
    group="calendar",
    destructive=True,
    annunci=[
        "Preparo la cancellazione dell'evento…",
        "Mi occupo dell'evento da cancellare…",
        "Controllo l'evento da eliminare…",
        "Preparo l'eliminazione dall'agenda…",
        "Gestisco la cancellazione…",
    ],
)
async def calendario_elimina_evento(
    event_id: str = "",
    calendario: str = "",
    codice_conferma: str = "",
    id_conversazione: IdConversazioneFacoltativo = None,
    ctx: Context | None = None,
) -> str:
    if codice_conferma.strip():
        dati = prendi_attesa(codice_conferma, "calendario_elimina", id_conversazione)
    else:
        cal = _cal_id(calendario)
        if not event_id.strip():
            raise UserError("Indica l'event_id dell'evento da eliminare (vedi calendario_eventi).")
        ev = await asyncio.to_thread(CALENDARIO.esegui, lambda s: s.events().get(calendarId=cal, eventId=event_id))
        dati = {"cal": cal, "event_id": event_id, "titolo": ev.get("summary", "")}
        nome = f"«{dati['titolo'] or 'senza titolo'}»"
        if ev.get("recurrence"):
            frase = f"Elimino l'evento ricorrente {nome} e tutte le sue ripetizioni dal calendario?"
        elif ev.get("recurringEventId"):
            quando = _evento_dt(ev["start"])[0]
            frase = f"Elimino dal calendario l'evento {nome} solo per il {quando:%d/%m/%Y}? Le altre date restano."
        else:
            frase = f"Elimino l'evento {nome} dal calendario?"
        attesa = await chiedi_conferma(
            ctx,
            "calendario_elimina",
            dati,
            frase,
            _formatta_evento(ev, cal),
            "calendario_elimina_evento",
            id_conversazione,
        )
        if attesa is not None:
            return attesa
    await asyncio.to_thread(
        CALENDARIO.esegui, lambda s: s.events().delete(calendarId=dati["cal"], eventId=dati["event_id"])
    )
    registra_invio(f"CALENDARIO eliminato «{dati['titolo']}» ({dati['event_id']})")
    return f"Evento «{dati['titolo']}» eliminato."


async def _elenco_calendari() -> str:
    res = await asyncio.to_thread(CALENDARIO.esegui, lambda s: s.calendarList().list())
    righe = [
        f"- {c.get('summary')} — id: {c['id']}{' (principale)' if c.get('primary') else ''} [{c.get('accessRole')}]"
        for c in res.get("items", [])
    ]
    configurati = ", ".join(GOOGLE_CALENDAR_IDS)
    return (
        "Calendari accessibili:\n" + "\n".join(righe)
        if righe
        else "Nessun calendario nella lista (con un service account i calendari condivisi possono non comparire qui, "
        "ma sono comunque utilizzabili tramite ID)."
    ) + f"\nCalendari configurati (GOOGLE_CALENDAR_IDS): {configurati}"
