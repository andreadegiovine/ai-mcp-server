"""Strumenti: Home Assistant (ricerca entità, stato, storico, servizi con regole di sicurezza)."""

import asyncio
import contextlib
import fnmatch
import json
import re
import ssl
import threading
import time
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import quote

import requests
from mcp.server.fastmcp import Context
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect as ws_connect

from nucleo.avanzamento import avanza
from nucleo.configurazione import DATA_DIR, TZ, env_bool, env_int, env_lista, env_str, logger
from nucleo.invii import chiedi_conferma, prendi_attesa
from nucleo.manutenzione import scrivi_registro
from nucleo.server import FUNZIONALITA, UserError, tool
from nucleo.utilita import GIORNI_BREVI, fa_quanto, fmt_dt, normalizza, now, parse_data_ora, tronca
from nucleo.workspace import IdConversazioneFacoltativo

HASS_URL = env_str("HASS_URL", "http://192.168.178.48:8123").rstrip("/")
HASS_TOKEN = env_str("HASS_TOKEN")
HASS_READ_ONLY = env_bool("HASS_READ_ONLY", False)
HASS_VERIFY_SSL = env_bool("HASS_VERIFY_SSL", True)
HASS_CACHE_TTL = env_int("HASS_CACHE_TTL", 10)
# Oltre questo numero di giorni hass_storico usa le statistiche a lungo termine invece dello storico dettagliato
HASS_STORICO_DETTAGLIO_GIORNI = max(1, env_int("HASS_STORICO_DETTAGLIO_GIORNI", 7))
_DEFAULT_HASS_DOMAINS = (
    "light,switch,fan,cover,climate,media_player,scene,script,input_boolean,input_number,"
    "input_select,input_text,input_button,input_datetime,button,vacuum,humidifier,water_heater,"
    "number,select,automation,notify,tts,persistent_notification,timer,counter,siren,valve,"
    "lawn_mower,todo,weather,lock,alarm_control_panel,remote,homeassistant,calendar"
)
HASS_ALLOWED_DOMAINS = set(env_lista("HASS_ALLOWED_DOMAINS", _DEFAULT_HASS_DOMAINS))
HASS_CONFIRM_DOMAINS = set(env_lista("HASS_CONFIRM_DOMAINS", "lock,alarm_control_panel"))
HASS_CONFIRM_ENTITIES = env_lista("HASS_CONFIRM_ENTITIES")
HASS_BLOCKED_ENTITIES = env_lista("HASS_BLOCKED_ENTITIES")
HASS_ALLOWED_ENTITIES = env_lista("HASS_ALLOWED_ENTITIES")


FUNZIONALITA["hass"] = env_bool("ENABLE_HASS", True) and bool(HASS_TOKEN)


RE_ENTITY = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
_RE_SLUG = re.compile(r"^[a-z0-9_]+$")
_ATTR_RUMOROSI = {
    "friendly_name",
    "unit_of_measurement",
    "icon",
    "entity_picture",
    "supported_features",
    "supported_color_modes",
    "attribution",
    "assumed_state",
    "editable",
    "id",
    "restored",
    "options",
    "effect_list",
    "source_list",
    "sound_mode_list",
    "hvac_modes",
    "fan_modes",
    "preset_modes",
    "swing_modes",
    "access_token",
    "entity_id",
    "device_trackers",
    "state_class",
    "min_color_temp_kelvin",
    "max_color_temp_kelvin",
    "min_mireds",
    "max_mireds",
}
_ATTR_SENSIBILI = re.compile(r"(token|password|passwd|secret|api_?key|code_format|access|credential)", re.I)
_SINONIMI = {
    "luce": "light",
    "luci": "light",
    "lampada": "light",
    "lampadina": "light",
    "faretti": "light",
    "interruttore": "switch",
    "presa": "switch",
    "prese": "switch",
    "spina": "switch",
    "tapparella": "cover",
    "tapparelle": "cover",
    "serranda": "cover",
    "tenda": "cover",
    "tende": "cover",
    "persiana": "cover",
    "garage": "cover garage",
    "cancello": "cover gate",
    "termostato": "climate",
    "clima": "climate",
    "condizionatore": "climate",
    "climatizzatore": "climate",
    "riscaldamento": "climate heat",
    "condizionatori": "climate",
    "ventilatore": "fan",
    "aspirapolvere": "vacuum",
    "robot": "vacuum",
    "serratura": "lock",
    "allarme": "alarm_control_panel",
    "scena": "scene",
    "scene": "scene",
    "automazione": "automation",
    "tv": "media_player tv",
    "televisore": "media_player tv",
    "cassa": "media_player",
    "speaker": "media_player",
    "altoparlante": "media_player",
    "temperatura": "temperature",
    "umidita": "humidity",
    "consumo": "power",
    "potenza": "power",
    "energia": "energy",
    "batteria": "battery",
    "autonomia": "range battery",
    "porta": "door",
    "finestra": "window",
    "movimento": "motion",
    "presenza": "occupancy presence",
    "sensore": "sensor",
    "pulsante": "button",
    "meteo": "weather",
}


class HassError(UserError):
    pass


class HassNonRaggiungibile(HassError):
    """Home Assistant spento, in riavvio o in errore: la richiesta non è stata eseguita, si può riprovare."""


class EntitaInesistente(UserError):
    """Può capitare anche mentre Home Assistant si sta avviando, prima che carichi tutte le entità."""


# Dati dei servizi da non scrivere in registri e risposte (es. il codice dell'allarme)
_DATI_SEGRETI = re.compile(r"(^|_)(code|pin|codice)$|password|passwd|secret|token|api_?key", re.I)


def dati_visibili(dati: Any) -> Any:
    """Copia dei dati di un servizio con codici e password nascosti."""
    if isinstance(dati, dict):
        return {
            k: "•••" if _DATI_SEGRETI.search(str(k)) and v not in (None, "") else dati_visibili(v)
            for k, v in dati.items()
        }
    if isinstance(dati, list | tuple):
        return [dati_visibili(v) for v in dati]
    return dati


class HassClient:
    def __init__(self, url: str, token: str) -> None:
        self.url = url
        self.token = token
        self.session = requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        self.session.verify = HASS_VERIFY_SSL
        retry = Retry(
            total=3,
            backoff_factor=0.4,
            status_forcelist=(502, 503, 504),
            allowed_methods=("GET",),
            raise_on_status=False,
        )
        self.session.mount("http://", HTTPAdapter(max_retries=retry, pool_maxsize=10))
        self.session.mount("https://", HTTPAdapter(max_retries=retry, pool_maxsize=10))
        self._lock = threading.Lock()
        self._stati: list[dict] | None = None
        self._stati_ts = 0.0
        self._aree: dict[str, str] = {}
        self._aree_ts = 0.0
        self._servizi: dict | None = None
        self._servizi_ts = 0.0
        self.audit = DATA_DIR / "hass_audit.log"

    def _req(self, metodo: str, path: str, grezzo: bool = False, **kw) -> Any:
        kw.setdefault("timeout", 15)
        try:
            r = self.session.request(metodo, f"{self.url}{path}", **kw)
        except requests.exceptions.SSLError as e:
            raise HassError(f"Errore SSL verso Home Assistant ({e}). Controlla HASS_URL/HASS_VERIFY_SSL.")
        except requests.exceptions.ConnectionError:
            raise HassNonRaggiungibile(f"Home Assistant non raggiungibile su {self.url}.")
        except requests.exceptions.Timeout:
            raise HassError("Home Assistant non ha risposto in tempo.")
        if r.status_code == 401:
            raise HassError("Token Home Assistant non valido o scaduto (HASS_TOKEN).")
        if r.status_code == 403:
            raise HassError("Operazione non autorizzata per questo utente di Home Assistant.")
        if r.status_code == 404:
            raise HassError("Risorsa non trovata in Home Assistant.")
        if r.status_code == 400:
            raise HassError(f"Richiesta rifiutata da Home Assistant: {r.text[:300]}")
        if r.status_code in (502, 503, 504):
            raise HassNonRaggiungibile(f"Home Assistant non è pronto (HTTP {r.status_code}).")
        if r.status_code >= 500:
            raise HassError(f"Errore interno di Home Assistant (HTTP {r.status_code}): {r.text[:200]}")
        r.raise_for_status()
        if grezzo:
            return r.content
        ct = r.headers.get("content-type", "")
        return r.json() if "json" in ct else r.text

    # --- letture ---
    def stati(self, forza: bool = False) -> list[dict]:
        with self._lock:
            if not forza and self._stati is not None and time.monotonic() - self._stati_ts < HASS_CACHE_TTL:
                return self._stati
        stati = self._req("GET", "/api/states")
        with self._lock:
            self._stati, self._stati_ts = stati, time.monotonic()
        return stati

    def stato(self, entity_id: str) -> dict:
        valida_entity(entity_id)
        try:
            return self._req("GET", f"/api/states/{entity_id}")
        except HassError as e:
            if "non trovata" in str(e):
                raise HassError(f"Entità '{entity_id}' inesistente. Usa hass_cerca_entita per trovare l'ID corretto.")
            raise

    def aree(self) -> dict[str, str]:
        with self._lock:
            if self._aree_ts and time.monotonic() - self._aree_ts < 300:
                return self._aree
        tpl = (
            "{{ {'e': states | map(attribute='entity_id') | list, "
            "'a': states | map(attribute='entity_id') | map('area_name') | list} | tojson }}"
        )
        try:
            testo = self._req("POST", "/api/template", json={"template": tpl})
            dati = json.loads(testo) if isinstance(testo, str) else testo
            mappa = {e: a for e, a in zip(dati["e"], dati["a"], strict=False) if a}
        except Exception as e:
            logger.warning(f"Aree HA non disponibili (serve un token admin per /api/template): {e}")
            with self._lock:  # restano quelle già note; si riprova tra un minuto, non a ogni ricerca
                self._aree_ts = time.monotonic() - 240
                return self._aree
        with self._lock:
            self._aree, self._aree_ts = mappa, time.monotonic()
        return mappa

    def servizi(self) -> dict[str, dict]:
        with self._lock:
            if self._servizi is not None and time.monotonic() - self._servizi_ts < 600:
                return self._servizi
        dati = self._req("GET", "/api/services")
        mappa = {d["domain"]: d.get("services", {}) for d in dati}
        with self._lock:
            self._servizi, self._servizi_ts = mappa, time.monotonic()
        return mappa

    def storico(self, entity_id: str, inizio: datetime, fine: datetime) -> list[dict]:
        """Storico dettagliato (recorder). Con minimal_response solo il primo punto ha gli attributi (unità)."""
        valida_entity(entity_id)
        dati = self._req(
            "GET",
            f"/api/history/period/{quote(inizio.astimezone(UTC).isoformat())}",
            params={
                "filter_entity_id": entity_id,
                "end_time": fine.astimezone(UTC).isoformat(),
                "minimal_response": "",
                "significant_changes_only": "",
            },
            timeout=30,
        )
        return dati[0] if dati else []

    def statistiche(self, entity_id: str, inizio: datetime, fine: datetime, periodo: str) -> list[dict]:
        """Statistiche a lungo termine (conservate senza scadenza): disponibili solo con l'API WebSocket."""
        valida_entity(entity_id)
        url = re.sub(r"^http", "ws", self.url) + "/api/websocket"
        contesto_ssl = None
        if url.startswith("wss"):
            contesto_ssl = ssl.create_default_context()
            if not HASS_VERIFY_SSL:
                contesto_ssl.check_hostname = False
                contesto_ssl.verify_mode = ssl.CERT_NONE
        richiesta = {
            "id": 1,
            "type": "recorder/statistics_during_period",
            "start_time": inizio.astimezone(UTC).isoformat(),
            "end_time": fine.astimezone(UTC).isoformat(),
            "statistic_ids": [entity_id],
            "period": periodo,
            "types": ["change", "mean", "min", "max"],
        }
        try:
            with ws_connect(url, ssl=contesto_ssl, proxy=None, open_timeout=15, max_size=20 * 1024 * 1024) as ws:
                msg = json.loads(ws.recv(timeout=15))
                if msg.get("type") == "auth_required":
                    ws.send(json.dumps({"type": "auth", "access_token": self.token}))
                    msg = json.loads(ws.recv(timeout=15))
                if msg.get("type") != "auth_ok":
                    raise HassError("Token Home Assistant non valido o scaduto (HASS_TOKEN).")
                ws.send(json.dumps(richiesta))
                while True:
                    risposta = json.loads(ws.recv(timeout=30))
                    if risposta.get("id") == 1 and risposta.get("type") == "result":
                        break
        except HassError:
            raise
        except TimeoutError:
            raise HassError("Home Assistant non ha risposto in tempo alla richiesta delle statistiche.")
        except ssl.SSLError as e:
            raise HassError(f"Errore SSL verso Home Assistant ({e}). Controlla HASS_URL/HASS_VERIFY_SSL.")
        except (OSError, WebSocketException, json.JSONDecodeError) as e:
            raise HassError(f"Statistiche di Home Assistant non raggiungibili su {url}: {e}")
        if not risposta.get("success"):
            errore = (risposta.get("error") or {}).get("message", "")
            raise HassError(f"Home Assistant ha rifiutato la richiesta delle statistiche: {errore}")
        return (risposta.get("result") or {}).get(entity_id, [])

    def immagine_telecamera(self, entity_id: str) -> bytes:
        return self._req("GET", f"/api/camera_proxy/{quote(entity_id)}", grezzo=True, timeout=20)

    # --- scritture ---
    def chiama_servizio(self, dominio: str, servizio: str, dati: dict, risposta: bool = False) -> Any:
        path = f"/api/services/{dominio}/{servizio}" + ("?return_response" if risposta else "")
        res = self._req("POST", path, json=dati, timeout=30)
        with self._lock:
            self._stati_ts = 0.0  # invalida cache
        return res

    def registra_audit(self, testo: str) -> None:
        scrivi_registro(self.audit, f"{now().isoformat(timespec='seconds')} {testo}")


HASS = HassClient(HASS_URL, HASS_TOKEN) if HASS_TOKEN else None


def valida_entity(entity_id: str) -> str:
    if not entity_id or not RE_ENTITY.match(entity_id):
        raise HassError(f"entity_id non valido: '{entity_id}' (formato atteso: dominio.nome, es. light.cucina)")
    return entity_id


def client_hass() -> HassClient:
    if HASS is None:
        raise UserError("Home Assistant non configurato (imposta HASS_URL e HASS_TOKEN).")
    return HASS


def _valore_attr(k: str, v: Any) -> str:
    if _ATTR_SENSIBILI.search(k):
        return "[nascosto]"
    if k == "brightness" and isinstance(v, (int, float)):
        return f"{round(v / 255 * 100)}%"
    s = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
    return s if len(s) <= 120 else s[:117] + "..."


def formatta_entita(e: dict, aree: dict[str, str], dettaglio: bool = False) -> str:
    eid = e.get("entity_id", "?")
    attrs = e.get("attributes", {}) or {}
    nome = attrs.get("friendly_name", "")
    unita = attrs.get("unit_of_measurement", "")
    riga = f"- {eid}"
    if nome:
        riga += f" «{nome}»"
    riga += f" = {e.get('state')}{(' ' + unita) if unita else ''}"
    if eid in aree:
        riga += f" [area: {aree[eid]}]"
    if dettaglio:
        with contextlib.suppress(Exception):
            lc = datetime.fromisoformat(e["last_changed"].replace("Z", "+00:00"))
            riga += f"\n    ultimo cambio: {fmt_dt(lc)} ({fa_quanto(lc)})"
        extra = [(k, v) for k, v in attrs.items() if k not in _ATTR_RUMOROSI and v is not None]
        for k, v in extra[:25]:
            riga += f"\n    {k}: {_valore_attr(k, v)}"
        for k in ("hvac_modes", "preset_modes", "fan_modes", "source_list", "options", "effect_list"):
            if attrs.get(k):
                riga += f"\n    {k}: {_valore_attr(k, attrs[k])}"
    else:
        utili = []
        for k in (
            "device_class",
            "current_temperature",
            "temperature",
            "hvac_action",
            "current_position",
            "brightness",
            "media_title",
            "media_artist",
            "volume_level",
            "battery_level",
        ):
            if attrs.get(k) is not None:
                utili.append(f"{k}={_valore_attr(k, attrs[k])}")
        if utili:
            riga += f" ({', '.join(utili[:4])})"
    return riga


def _testo_ricerca(e: dict, aree: dict[str, str]) -> str:
    attrs = e.get("attributes", {}) or {}
    return normalizza(
        " ".join(
            str(x)
            for x in (
                e["entity_id"],
                attrs.get("friendly_name", ""),
                aree.get(e["entity_id"], ""),
                attrs.get("device_class", ""),
                e["entity_id"].split(".")[0],
            )
        )
    )


def cerca_entita(
    stati: list[dict], aree: dict[str, str], testo: str = "", dominio: str = "", area: str = ""
) -> list[tuple[float, dict]]:
    dominio = (dominio or "").strip().lower()
    area_n = normalizza(area) if area else ""
    toks = []
    for t in normalizza(testo).split():
        if t in _SINONIMI:
            toks.append((t, _SINONIMI[t].split()))
        elif len(t) > 1 and t not in ("il", "la", "lo", "le", "di", "del", "della", "in", "e", "dei", "delle"):
            toks.append((t, []))
    risultati = []
    for e in stati:
        eid = e["entity_id"]
        if dominio and not eid.startswith(dominio + "."):
            continue
        if (
            area_n
            and area_n not in normalizza(aree.get(eid, ""))
            and area_n not in normalizza(e.get("attributes", {}).get("friendly_name", ""))
        ):
            continue
        hay = _testo_ricerca(e, aree)
        parole = hay.split()
        punteggio = 0.0
        trovati = 0
        for t, sin in toks:
            if t in hay or any(s in hay for s in sin):
                trovati += 1
                punteggio += 3 if re.search(rf"\b{re.escape(t)}\b", hay) else 2
            else:
                migliore = max((SequenceMatcher(None, t, p).ratio() for p in parole), default=0)
                if migliore >= 0.8:
                    trovati += 1
                    punteggio += migliore
        if toks and trovati == 0:
            continue
        punteggio += trovati * 5 - (len(toks) - trovati) * 4
        if e.get("state") in ("unavailable", "unknown"):
            punteggio -= 1
        risultati.append((punteggio, e))
    risultati.sort(key=lambda x: (-x[0], x[1]["entity_id"]))
    return risultati


@tool(
    "hass_cerca_entita",
    title="Cerca dispositivi della casa",
    description=(
        "Cerca entità di Home Assistant per nome, stanza/area, tipo o dominio e ne mostra lo stato attuale. "
        "Capisce termini italiani (luce, tapparella, termostato, temperatura, batteria, consumo...). "
        "Esempi: testo='temperatura soggiorno'; testo='mokka autonomia'; dominio='light' area='cucina'. "
        "Usalo SEMPRE per trovare l'entity_id corretto prima di leggere o controllare un dispositivo. "
        "Senza parametri restituisce la panoramica della casa: entità per dominio, aree e cosa è attivo ora "
        "(luci accese, dispositivi in funzione, porte/finestre aperte, clima, media, avvisi)."
    ),
    group="hass",
    read_only=True,
    annunci=[
        "Cerco il dispositivo…",
        "Do un'occhiata alla casa…",
        "Vedo se trovo il dispositivo…",
        "Cerco tra le entità…",
        "Cerco tra i dispositivi…",
    ],
)
async def hass_cerca_entita(testo: str = "", dominio: str = "", area: str = "", limite: int = 25) -> str:
    if not (testo.strip() or dominio.strip() or area.strip()):
        return await _panoramica()
    h = client_hass()
    stati, aree = await asyncio.gather(asyncio.to_thread(h.stati), asyncio.to_thread(h.aree))
    risultati = cerca_entita(stati, aree, testo, dominio, area)
    limite = max(1, min(int(limite or 25), 100))
    if not risultati:
        return (
            f"Nessuna entità trovata per testo='{testo}' dominio='{dominio}' area='{area}'. "
            f"Prova termini diversi, o hass_cerca_entita senza parametri per vedere domini e aree."
        )
    righe = [formatta_entita(e, aree) for _, e in risultati[:limite]]
    extra = f"\n(+{len(risultati) - limite} altre: affina la ricerca)" if len(risultati) > limite else ""
    return f"{min(len(risultati), limite)} entità trovate:\n" + "\n".join(righe) + extra


@tool(
    "hass_stato",
    title="Stato dei dispositivi",
    description=(
        "Legge lo stato attuale (in tempo reale) e tutti gli attributi di una o più entità di Home Assistant. "
        "entity_id: uno o più ID separati da virgola (es. 'sensor.temperatura_soggiorno,light.cucina')."
    ),
    group="hass",
    read_only=True,
    annunci=[
        "Controllo il dispositivo…",
        "Leggo lo stato…",
        "Verifico lo stato…",
        "Verifico il dispositivo…",
        "Controllo lo stato…",
    ],
)
async def hass_stato(entity_id: str) -> str:
    h = client_hass()
    ids = [x.strip() for x in entity_id.split(",") if x.strip()][:20]
    if not ids:
        raise UserError("Specifica almeno un entity_id.")
    for i in ids:
        valida_entity(i)
    aree = await asyncio.to_thread(h.aree)
    risultati = await asyncio.gather(*[asyncio.to_thread(h.stato, i) for i in ids], return_exceptions=True)
    righe = []
    for i, r in zip(ids, risultati, strict=False):
        righe.append(f"- {i}: {r}" if isinstance(r, Exception) else formatta_entita(r, aree, dettaglio=True))
    return "\n".join(righe)


async def _panoramica() -> str:
    h = client_hass()
    stati, aree = await asyncio.gather(asyncio.to_thread(h.stati, True), asyncio.to_thread(h.aree))
    domini: dict[str, int] = {}
    for e in stati:
        d = e["entity_id"].split(".")[0]
        domini[d] = domini.get(d, 0) + 1
    righe = [
        f"Home Assistant: {len(stati)} entità",
        "Domini: " + ", ".join(f"{d} ({n})" for d, n in sorted(domini.items(), key=lambda x: -x[1])),
    ]
    nomi_aree = sorted(set(aree.values()))
    if nomi_aree:
        righe.append("Aree: " + ", ".join(nomi_aree))

    def sel(pred, titolo, max_n=30):
        trovati = [e for e in stati if pred(e)]
        if trovati:
            righe.append(f"\n{titolo} ({len(trovati)}):")
            righe.extend(formatta_entita(e, aree) for e in trovati[:max_n])

    dc = lambda e: e.get("attributes", {}).get("device_class")  # noqa: E731
    sel(lambda e: e["entity_id"].startswith("light.") and e["state"] == "on", "Luci accese")
    sel(
        lambda e: e["entity_id"].startswith(("switch.", "fan.", "vacuum.")) and e["state"] in ("on", "cleaning"),
        "Interruttori/dispositivi accesi",
    )
    sel(
        lambda e: (
            e["entity_id"].startswith("binary_sensor.")
            and dc(e) in ("door", "window", "garage_door", "opening")
            and e["state"] == "on"
        ),
        "Porte/finestre aperte",
    )
    sel(lambda e: e["entity_id"].startswith("cover.") and e["state"] in ("open", "opening"), "Coperture aperte")
    sel(lambda e: e["entity_id"].startswith("climate.") and e["state"] not in ("off", "unavailable"), "Clima attivo")
    sel(lambda e: e["entity_id"].startswith("media_player.") and e["state"] in ("playing", "paused"), "Media")
    sel(lambda e: e["entity_id"].startswith(("lock.", "alarm_control_panel.")), "Sicurezza")
    sel(
        lambda e: (
            e["entity_id"].startswith("persistent_notification.")
            or (e["entity_id"].startswith("update.") and e["state"] == "on")
        ),
        "Notifiche/aggiornamenti",
        10,
    )
    non_disp = sum(1 for e in stati if e["state"] == "unavailable")
    if non_disp:
        righe.append(f"\nEntità non disponibili: {non_disp}")
    return "\n".join(righe)


_PERIODI = {"hour": "ora", "day": "giorno", "month": "mese"}  # "un valore per …"
_MESI_BREVI = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"]
_MAX_GIORNI_STORICO = 3660


def _num(v: float) -> str:
    return f"{round(v, 2):g}"


def _intervallo_storico(ore: float, inizio: str, fine: str) -> tuple[datetime, datetime, str]:
    """Inizio e fine del periodo richiesto, più la descrizione da mostrare."""
    adesso = now()
    if not inizio.strip():
        if fine.strip():
            raise UserError("Con 'fine' indica anche 'inizio' (es. inizio='2026-11-01', fine='2026-11-30').")
        ore = max(0.1, min(float(ore or 24), _MAX_GIORNI_STORICO * 24))
        return adesso - timedelta(hours=ore), adesso, f"ultime {ore:g} ore"
    da, da_ora = parse_data_ora(inizio, passato=True)
    a_ora = False
    if fine.strip():
        a, a_ora = parse_data_ora(fine, passato=True)
        if not a_ora:
            a += timedelta(days=1)  # una data senza ora comprende tutto quel giorno
    else:
        a = adesso if da_ora else da + timedelta(days=1)
    a = min(a, adesso)
    if da >= a:
        raise UserError("Il periodo richiesto è vuoto o nel futuro: controlla inizio e fine.")
    if a - da > timedelta(days=_MAX_GIORNI_STORICO):
        raise UserError(f"Periodo troppo lungo: al massimo {_MAX_GIORNI_STORICO // 365} anni.")
    solo_date = not da_ora and (not fine.strip() or not a_ora) and a < adesso
    if solo_date:
        ultimo = (a - timedelta(days=1)).date()
        descrizione = f"il {da:%d/%m/%Y}" if ultimo == da.date() else f"dal {da:%d/%m/%Y} al {ultimo:%d/%m/%Y}"
    else:
        descrizione = f"dal {fmt_dt(da)} al {fmt_dt(a)}"
    return da, a, descrizione


def _unita(h: HassClient, entity_id: str, dati: list[dict]) -> str:
    unita = ((dati[0].get("attributes") or {}) if dati else {}).get("unit_of_measurement", "")
    if not unita:
        with contextlib.suppress(Exception):
            unita = (h.stato(entity_id).get("attributes") or {}).get("unit_of_measurement", "")
    return unita or ""


def _media_nel_tempo(punti: list[tuple[datetime, Any]], inizio: datetime | None, fine: datetime | None) -> float | None:
    """Media pesata sulla durata: 20° per 12 ore e 24° per un minuto fanno 20°, non 22°."""
    totale = durata = 0.0
    for i, (ts, stato) in enumerate(punti):
        successivo = punti[i + 1][0] if i + 1 < len(punti) else (fine or ts)
        with contextlib.suppress(TypeError, ValueError):  # 'unavailable': quel tratto non conta
            valore = float(stato)
            secondi = max(0.0, (successivo - max(ts, inizio or ts)).total_seconds())
            totale += valore * secondi
            durata += secondi
    return totale / durata if durata else None


def _variazione_contatore(classe: str, valori: list[float]) -> float | None:
    """Consumo nel periodo di un contatore (energia, acqua, gas); None se l'entità non è un contatore."""
    if classe == "total":  # può anche scendere (es. scambio con la rete)
        return valori[-1] - valori[0]
    if classe != "total_increasing":
        return None
    totale = 0.0
    for prima, dopo in zip(valori, valori[1:], strict=False):
        if dopo >= prima:
            totale += dopo - prima
        elif dopo < prima * 0.9:  # come Home Assistant: un calo netto è un azzeramento, uno piccolo è rumore
            totale += dopo
    return totale


def _formatta_dettaglio(
    entity_id: str,
    descrizione: str,
    dati: list[dict],
    unita: str,
    inizio: datetime | None = None,
    fine: datetime | None = None,
) -> str:
    punti = []
    for d in dati:
        with contextlib.suppress(Exception):
            ts = datetime.fromisoformat((d.get("last_changed") or d.get("last_updated")).replace("Z", "+00:00"))
            punti.append((ts, d.get("state")))
    numerici = []
    for ts, s in punti:
        with contextlib.suppress(TypeError, ValueError):
            numerici.append((ts, float(s)))
    u = f" {unita}" if unita else ""
    righe = [f"Storico {entity_id} – {descrizione} ({len(punti)} cambi di stato)"]
    if numerici and len(numerici) >= len(punti) * 0.8:
        valori = [v for _, v in numerici]
        imin = min(range(len(valori)), key=valori.__getitem__)
        imax = max(range(len(valori)), key=valori.__getitem__)
        attributi = (dati[0].get("attributes") or {}) if dati else {}
        variazione = _variazione_contatore(attributi.get("state_class", ""), valori)
        if variazione is not None:
            righe.append(f"Consumo nel periodo (variazione del contatore): {_num(variazione)}{u}")
            riepilogo = ""
        else:
            media = _media_nel_tempo(punti, inizio, fine)
            riepilogo = f" · Media: {sum(valori) / len(valori) if media is None else media:.2f}{u}"
        righe.append(
            f"Ultimo valore: {valori[-1]:g}{u} · Min: {valori[imin]:g}{u} ({fmt_dt(numerici[imin][0])}) · "
            f"Max: {valori[imax]:g}{u} ({fmt_dt(numerici[imax][0])}){riepilogo}"
        )
        passo = max(1, len(numerici) // 24)
        campioni = numerici[::passo][-24:]
        righe.append("Andamento: " + " | ".join(f"{ts.astimezone(TZ):%d/%m %H:%M} {v:g}" for ts, v in campioni))
    else:
        for ts, s in punti[-40:]:
            righe.append(f"- {fmt_dt(ts)}: {s}")
        if len(punti) > 40:
            righe.insert(1, f"(mostrati gli ultimi 40 di {len(punti)})")
    return "\n".join(righe)


def _etichetta(ts: datetime, periodo: str) -> str:
    if periodo == "hour":
        return f"{ts:%d/%m %H:%M}"
    if periodo == "day":
        return f"{GIORNI_BREVI[ts.weekday()]} {ts:%d/%m}"
    return f"{_MESI_BREVI[ts.month - 1]} {ts.year}"


def _inizio_statistica(v: Any) -> datetime:
    if isinstance(v, int | float):
        return datetime.fromtimestamp(v / 1000, UTC)  # HA recenti: millisecondi
    return datetime.fromisoformat(str(v).replace("Z", "+00:00"))


def _formatta_statistiche(entity_id: str, descrizione: str, periodo: str, stats: list[dict], unita: str) -> str:
    nome_periodo = _PERIODI[periodo]
    u = f" {unita}" if unita else ""
    righe = [f"Statistiche a lungo termine di {entity_id} – {descrizione} (un valore per {nome_periodo})"]
    voci = [(_inizio_statistica(r["start"]).astimezone(TZ), r) for r in stats if r.get("start") is not None]
    etichetta = lambda ts: _etichetta(ts, periodo)  # noqa: E731
    variazioni = [(ts, r["change"]) for ts, r in voci if r.get("change") is not None]
    medie = [(ts, r) for ts, r in voci if r.get("mean") is not None]
    if variazioni:
        # Contatori (energia, acqua, gas): la variazione di ogni periodo è il consumo/produzione
        totale = sum(v for _, v in variazioni)
        ts_max, v_max = max(variazioni, key=lambda x: x[1])
        righe.append(f"Totale nel periodo: {_num(totale)}{u} · Picco: {_num(v_max)}{u} ({etichetta(ts_max)})")
        elenco = variazioni
        valore = lambda v: v  # noqa: E731
    elif medie:
        # Misure (temperatura, potenza, umidità): media, minimo e massimo di ogni periodo
        minimo = min(medie, key=lambda x: x[1].get("min", x[1]["mean"]))
        massimo = max(medie, key=lambda x: x[1].get("max", x[1]["mean"]))
        media = sum(r["mean"] for _, r in medie) / len(medie)
        righe.append(
            f"Media: {_num(media)}{u} · Min: {_num(minimo[1].get('min', minimo[1]['mean']))}{u} "
            f"({etichetta(minimo[0])}) · Max: {_num(massimo[1].get('max', massimo[1]['mean']))}{u} "
            f"({etichetta(massimo[0])})"
        )
        elenco = medie
        valore = lambda r: r["mean"]  # noqa: E731
    else:
        return f"Le statistiche di {entity_id} nel periodo richiesto non contengono valori utilizzabili."
    if len(elenco) > 62:
        righe.append(f"(mostrati gli ultimi 62 di {len(elenco)} valori)")
    titolo = "Per " + nome_periodo + (" (media)" if not variazioni else "")
    righe.append(titolo + ": " + " | ".join(f"{etichetta(ts)} {_num(valore(v))}" for ts, v in elenco[-62:]))
    return "\n".join(righe)


@tool(
    "hass_storico",
    title="Storico dei dispositivi",
    description=(
        "Storico di un'entita' di Home Assistant. Periodo: le ultime N ore ('ore'), oppure 'inizio' e 'fine' "
        "(es. '2026-11-01', '2026-11-30', '18/11/2026 15:30', 'ieri'; una data senza ora vale tutto il giorno; "
        "solo 'inizio' = quel giorno, o fino ad ora se c'e' l'orario). Fino a "
        f"{HASS_STORICO_DETTAGLIO_GIORNI} giorni restituisce lo storico dettagliato (min/max/media e andamento "
        "per i sensori numerici, cambi di stato per gli altri); per periodi piu' lunghi o gia' cancellati dal "
        "recorder usa le statistiche a lungo termine (totali per ora/giorno/mese di consumi e contatori, "
        "medie per temperature e potenze). Es: 'quanto ha consumato oggi', 'quando si e' aperta la porta', "
        "'consumo di novembre', 'temperatura media dell'anno scorso'."
    ),
    group="hass",
    read_only=True,
    annunci=[
        "Consulto lo storico…",
        "Controllo i dati degli ultimi giorni…",
        "Vedo l'andamento…",
        "Scarico lo storico…",
        "Rileggo le misurazioni precedenti…",
    ],
    avanzamento="Preparo lo storico…",
)
async def hass_storico(
    entity_id: str, ore: float = 24, inizio: str = "", fine: str = "", ctx: Context | None = None
) -> str:
    h = client_hass()
    entity_id = entity_id.strip()
    valida_entity(entity_id)
    da, a, descrizione = _intervallo_storico(ore, inizio, fine)
    durata = a - da
    nota = ""
    if durata <= timedelta(days=HASS_STORICO_DETTAGLIO_GIORNI):
        avanza("Leggo lo storico di Home Assistant")
        dati = await asyncio.to_thread(h.storico, entity_id, da, a)
        if dati:
            avanza(f"Riassumo {_numero(len(dati))} valori")
            unita = await asyncio.to_thread(_unita, h, entity_id, dati)
            return _formatta_dettaglio(entity_id, descrizione, dati, unita, da, a)
        nota = "Nessun dato nello storico dettagliato (il recorder di solito conserva 10 giorni): uso le statistiche.\n"
    periodo = "hour" if durata <= timedelta(days=2) else "day" if durata <= timedelta(days=62) else "month"
    avanza("Leggo le statistiche a lungo termine")
    stats = await asyncio.to_thread(h.statistiche, entity_id, da, a, periodo)
    if not stats:
        return (
            f"Nessun dato per {entity_id} {descrizione}. Lo storico dettagliato copre di solito gli ultimi "
            "10 giorni; le statistiche a lungo termine esistono solo per i sensori con state_class "
            "(consumi, contatori, temperature, potenze)."
        )
    unita = await asyncio.to_thread(_unita, h, entity_id, [])
    return nota + _formatta_statistiche(entity_id, descrizione, periodo, stats, unita)


def _numero(n: int) -> str:
    return f"{n:,}".replace(",", ".")


@tool(
    "hass_servizi",
    title="Azioni disponibili della casa",
    description=(
        "Elenca i servizi (azioni) disponibili per un dominio di Home Assistant con i relativi parametri, "
        "es. dominio='climate' o 'media_player'."
    ),
    group="hass",
    read_only=True,
    annunci=[
        "Controllo le azioni disponibili…",
        "Vedo cosa si può fare…",
        "Consulto i servizi…",
        "Verifico le opzioni del dispositivo…",
        "Controllo cosa si può fare…",
    ],
)
async def hass_servizi(dominio: str) -> str:
    h = client_hass()
    dominio = dominio.strip().lower()
    servizi = await asyncio.to_thread(h.servizi)
    if dominio not in servizi:
        raise UserError(f"Dominio '{dominio}' senza servizi. Domini disponibili: {', '.join(sorted(servizi))}")
    righe = [
        f"Servizi del dominio {dominio}"
        + ("" if dominio in HASS_ALLOWED_DOMAINS else " (ATTENZIONE: dominio non abilitato al controllo)")
    ]
    for nome, info in sorted(servizi[dominio].items()):
        if not _servizio_permesso(dominio, nome):
            continue
        campi = info.get("fields", {}) or {}
        desc_campi = ", ".join(
            f"{k}{'*' if v.get('required') else ''}"
            + (f" (es. {v['example']})" if v.get("example") is not None else "")
            for k, v in campi.items()
            if isinstance(v, dict) and k != "advanced_fields"
        )
        righe.append(
            f"- {dominio}.{nome}: {info.get('description', '')[:150]}"
            + (f"\n    parametri: {desc_campi}" if desc_campi else "")
        )
    return "\n".join(righe)


_SERVIZI_HOMEASSISTANT = {"turn_on", "turn_off", "toggle", "update_entity"}
# Verbi per la domanda di conferma ("Confermi: apro Basculante Garage?")
_AZIONI_VOCALI = {
    "unlock": "sblocco",
    "lock": "blocco",
    "open": "apro",
    "open_cover": "apro",
    "close_cover": "chiudo",
    "stop_cover": "fermo",
    "toggle": "inverto",
    "turn_on": "accendo",
    "turn_off": "spengo",
    "alarm_disarm": "disattivo l'allarme",
    "alarm_arm_away": "attivo l'allarme fuori casa",
    "alarm_arm_home": "attivo l'allarme in casa",
    "alarm_arm_night": "attivo l'allarme notte",
    "set_cover_position": "sposto",
    "apply": "applico uno scenario a",
    "create": "preparo uno scenario con",
}
_DOMINI_SENZA_ENTITA = {"notify", "persistent_notification", "script", "scene", "tts"}


def _servizio_permesso(dominio: str, servizio: str) -> bool:
    if dominio == "homeassistant":
        return servizio in _SERVIZI_HOMEASSISTANT
    if servizio.startswith("reload") or servizio.endswith("_reload") or "config" in servizio:
        return False
    if dominio == "automation" and servizio not in ("trigger", "turn_on", "turn_off", "toggle"):
        return False
    return True


def corrisponde_pattern(entity_id: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(entity_id, p) for p in patterns)


def _richiede_conferma(entita: dict) -> bool:
    eid = entita["entity_id"]
    dom = eid.split(".")[0]
    if dom in HASS_CONFIRM_DOMAINS or corrisponde_pattern(eid, HASS_CONFIRM_ENTITIES):
        return True
    dc = (entita.get("attributes") or {}).get("device_class")
    return dom == "cover" and dc in ("garage", "gate", "door")


@tool(
    "hass_esegui_servizio",
    title="Controllo dei dispositivi",
    description=(
        "Esegue un servizio (azione) di Home Assistant su una o più entità. Esempi:\n"
        "- accendere luce al 50%: dominio='light' servizio='turn_on' entity_id='light.cucina' "
        "dati={\"brightness_pct\":50}\n"
        "- spegnere: servizio='turn_off'; invertire: 'toggle'\n"
        "- tapparella: dominio='cover' servizio='open_cover'/'close_cover'/'set_cover_position' "
        "dati={\"position\":30}\n"
        "- termostato: dominio='climate' servizio='set_temperature' dati={\"temperature\":21}\n"
        "- volume: dominio='media_player' servizio='volume_set' dati={\"volume_level\":0.3}\n"
        "- scena/script: dominio='scene' servizio='turn_on' entity_id='scene.cinema'\n"
        "- previsioni: dominio='weather' servizio='get_forecasts' dati={\"type\":\"daily\"}\n"
        "entity_id accetta più ID separati da virgola. Trova prima gli ID con hass_cerca_entita. "
        "Serrature, allarmi, garage e cancelli richiedono la conferma dell'utente: la prima chiamata restituisce "
        "la domanda da fare; solo dopo il sì richiama con il codice_conferma ricevuto."
    ),
    group="hass",
    destructive=True,
    annunci=[
        "Preparo il comando…",
        "Mi occupo del dispositivo…",
        "Preparo l'azione…",
        "Gestisco il dispositivo…",
        "Lavoro sul dispositivo…",
    ],
)
async def hass_esegui_servizio(
    dominio: str = "",
    servizio: str = "",
    entity_id: str = "",
    dati: dict[str, Any] | None = None,
    codice_conferma: str = "",
    id_conversazione: IdConversazioneFacoltativo = None,
    ctx: Context | None = None,
) -> str:
    h = client_hass()
    if HASS_READ_ONLY:
        raise UserError("Home Assistant è configurato in sola lettura (HASS_READ_ONLY=true).")
    confermato = False
    if codice_conferma.strip():
        richiesta = prendi_attesa(codice_conferma, "hass_servizio", id_conversazione)
        dominio, servizio, entity_id, dati = (
            richiesta["dominio"],
            richiesta["servizio"],
            richiesta["entity_id"],
            richiesta["dati"],
        )
        confermato = True
    dominio, servizio = _controlla_servizio(dominio, servizio)
    ids, dati = _estrai_entita(entity_id, dati)

    servizi = await asyncio.to_thread(h.servizi)
    if dominio not in servizi or servizio not in servizi[dominio]:
        disponibili = ", ".join(sorted(servizi.get(dominio, {}))) or "nessuno"
        raise UserError(f"Servizio {dominio}.{servizio} inesistente. Servizi di {dominio}: {disponibili}")
    vuole_risposta = "response" in servizi[dominio][servizio]
    if not ids and dominio not in _DOMINI_SENZA_ENTITA:
        raise UserError("Specifica entity_id (usa hass_cerca_entita per trovarlo).")

    sensibili = await _controlla_entita(h, dominio, ids, servizio, dati)
    if sensibili and not confermato:
        aree = await asyncio.to_thread(h.aree)
        stati = {e["entity_id"]: e for e in await asyncio.to_thread(h.stati)}
        nomi = [(stati.get(i, {}).get("attributes") or {}).get("friendly_name") or i for i in sensibili]
        frase = f"Confermi: {azione_vocale(dominio, servizio)} {', '.join(nomi)}?"
        anteprima = f"Servizio: {dominio}.{servizio}\nEntità: {', '.join(ids or sensibili)}" + (
            f"\nDati: {json.dumps(dati_visibili(dati), ensure_ascii=False)}" if dati else ""
        )
        anteprima += "\n" + "\n".join(formatta_entita(stati[i], aree) for i in sensibili if i in stati)
        richiesta = {"dominio": dominio, "servizio": servizio, "entity_id": ",".join(ids), "dati": dati}
        attesa = await chiedi_conferma(
            ctx, "hass_servizio", richiesta, frase, anteprima, "hass_esegui_servizio", id_conversazione
        )
        if attesa is not None:
            return attesa
        confermato = True

    if ids:
        dati["entity_id"] = ids if len(ids) > 1 else ids[0]
    visibili = json.dumps(dati_visibili(dati), ensure_ascii=False)
    h.registra_audit(f"CALL {dominio}.{servizio} {visibili} confermato={confermato}")
    logger.info(f"[hass] {dominio}.{servizio} {visibili}")
    risposta = await asyncio.to_thread(h.chiama_servizio, dominio, servizio, dati, vuole_risposta)
    return await _esito_servizio(h, dominio, servizio, ids, risposta)


def _controlla_servizio(dominio: str, servizio: str) -> tuple[str, str]:
    """Normalizza e valida dominio e servizio secondo le regole di sicurezza."""
    dominio, servizio = dominio.strip().lower(), servizio.strip().lower()
    if "." in servizio and not dominio:
        dominio, servizio = servizio.split(".", 1)
    if not _RE_SLUG.match(dominio) or not _RE_SLUG.match(servizio):
        raise UserError("Dominio o servizio non validi.")
    if dominio not in HASS_ALLOWED_DOMAINS:
        raise UserError(
            f"Il dominio '{dominio}' non è abilitato al controllo. Domini consentiti: "
            f"{', '.join(sorted(HASS_ALLOWED_DOMAINS))}"
        )
    if not _servizio_permesso(dominio, servizio):
        raise UserError(f"Il servizio {dominio}.{servizio} non è consentito per motivi di sicurezza.")
    return dominio, servizio


def _estrai_entita(entity_id: str, dati: dict[str, Any] | None) -> tuple[list[str], dict[str, Any]]:
    """Riunisce gli entity_id dal parametro e dai dati; rifiuta i target per area, dispositivo, piano o etichetta."""
    dati = dict(dati or {})
    if isinstance(dati.get("target"), dict):
        dati.update(dati.pop("target"))
    ids_param = [x.strip() for x in entity_id.split(",") if x.strip()]
    ids_dati = dati.pop("entity_id", [])
    ids_dati = [ids_dati] if isinstance(ids_dati, str) else list(ids_dati or [])
    for chiave in ("area_id", "device_id", "floor_id", "label_id"):
        if chiave in dati:
            raise UserError(f"Il parametro '{chiave}' non è consentito: indica esplicitamente gli entity_id.")
    return list(dict.fromkeys(ids_param + [str(x).strip() for x in ids_dati])), dati


def azione_vocale(dominio: str, servizio: str) -> str:
    """Verbo per la domanda di conferma: 'unlock' -> 'sblocco'."""
    if dominio == "script" and servizio not in _AZIONI_VOCALI:
        return "eseguo lo script"
    return _AZIONI_VOCALI.get(servizio, servizio.replace("_", " "))


def _entita_nei_dati(dominio: str, servizio: str, dati: dict[str, Any] | None) -> list[str]:
    """Entità su cui un servizio agisce senza che siano in entity_id: contano come le altre per la sicurezza."""
    trovate: list[str] = []
    if dominio == "script" and servizio not in ("turn_on", "turn_off", "toggle"):
        trovate.append(f"script.{servizio}")  # script.apri_cancello equivale a script.turn_on su quello script
    if dominio == "scene":  # apply e create: gli stati da applicare, entità per entità
        for chiave in ("entities", "snapshot_entities"):
            valore = (dati or {}).get(chiave)
            if isinstance(valore, str):
                valore = [x.strip() for x in valore.split(",") if x.strip()]
            trovate += [str(x).strip() for x in (valore or [])]
    return list(dict.fromkeys(trovate))


async def _controlla_entita(
    h: HassClient, dominio: str, ids: list[str], servizio: str = "", dati: dict[str, Any] | None = None
) -> list[str]:
    """Verifica esistenza, dominio e liste di sicurezza; ritorna le entità che richiedono conferma."""
    stati = {e["entity_id"]: e for e in await asyncio.to_thread(h.stati)}
    sensibili = []
    indirette = [x for x in _entita_nei_dati(dominio, servizio, dati) if x not in ids]
    for eid in ids + indirette:
        if eid == "all":
            raise UserError("entity_id 'all' non consentito: elenca le entità esplicitamente.")
        valida_entity(eid)
        if eid not in stati:
            stati.update({e["entity_id"]: e for e in await asyncio.to_thread(h.stati, True)})
            if eid not in stati and dominio == "script" and eid in indirette:
                stati[eid] = {"entity_id": eid}  # script rinominato: il servizio esiste, l'entità ha un altro nome
            if eid not in stati:
                raise EntitaInesistente(f"Entità '{eid}' inesistente. Usa hass_cerca_entita.")
        dom_e = eid.split(".")[0]
        if (
            eid not in indirette
            and dominio != "homeassistant"
            and dom_e != dominio
            and dominio not in ("tts", "notify", "media_player")
        ):
            raise UserError(
                f"L'entità {eid} non appartiene al dominio '{dominio}' (usa dominio='{dom_e}' oppure 'homeassistant')."
            )
        if dom_e not in HASS_ALLOWED_DOMAINS:
            raise UserError(f"Le entità del dominio '{dom_e}' non sono controllabili.")
        if corrisponde_pattern(eid, HASS_BLOCKED_ENTITIES):
            raise UserError(f"L'entità {eid} è bloccata dalla configurazione di sicurezza.")
        if HASS_ALLOWED_ENTITIES and not corrisponde_pattern(eid, HASS_ALLOWED_ENTITIES):
            raise UserError(f"L'entità {eid} non è nell'elenco delle entità controllabili.")
        if _richiede_conferma(stati[eid]):
            sensibili.append(eid)
    return sensibili


async def _esito_servizio(h: HassClient, dominio: str, servizio: str, ids: list[str], risposta: Any) -> str:
    """Testo di esito: risposta del servizio (se c'è) e nuovo stato delle entità."""
    righe = [f"Eseguito {dominio}.{servizio}" + (f" su {', '.join(ids)}" if ids else "")]
    if isinstance(risposta, dict) and risposta.get("service_response"):
        righe.append(
            "Risposta: " + tronca(json.dumps(risposta["service_response"], ensure_ascii=False, indent=1), 6000)
        )
    if ids:
        await asyncio.sleep(1.0)
        aree = await asyncio.to_thread(h.aree)
        nuovi = await asyncio.gather(*[asyncio.to_thread(h.stato, i) for i in ids[:10]], return_exceptions=True)
        righe.append("Stato attuale:")
        for i, n in zip(ids, nuovi, strict=False):
            righe.append(f"- {i}: {n}" if isinstance(n, Exception) else formatta_entita(n, aree))
    return "\n".join(righe)
