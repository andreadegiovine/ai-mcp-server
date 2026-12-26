"""Strumenti: timer e sveglie multipli e persistenti, che suonano sull'Echo (bridge vocale)."""

import asyncio
import secrets
import time
from collections import deque
from datetime import datetime
from typing import Literal

from nucleo import echo_bridge
from nucleo.configurazione import DATA_DIR, TZ, env_bool, logger
from nucleo.server import FUNZIONALITA, UserError, tool
from nucleo.utilita import (
    GIORNI,
    JsonStore,
    _parse_ora,
    fmt_dt,
    fmt_durata,
    normalizza,
    now,
    parse_data_ora,
    parse_durata,
)

# timer e sveglie suonano sull'Echo: senza bridge non avrebbero modo di avvisare
FUNZIONALITA["timer"] = env_bool("ENABLE_TIMER", True) and echo_bridge.attivo()

GIORNI_RIPETIZIONE = {
    "feriali": "feriali",
    "lavorativi": "feriali",
    "weekend": "weekend",
    "fine settimana": "weekend",
    "tutti": "tutti",
    "ogni giorno": "tutti",
    "tutti i giorni": "tutti",
}


def _voce_valida(t) -> bool:
    return (
        isinstance(t, dict)
        and isinstance(t.get("fine"), int | float)
        and isinstance(t.get("durata", 0), int | float)
        and all(isinstance(t.get(c), str) for c in ("id", "tipo", "etichetta"))
    )


class GestoreTimer:
    def __init__(self) -> None:
        self.store = JsonStore(DATA_DIR / "timers.json", {"attivi": [], "scaduti": []})
        self.timer: dict[str, dict] = {}
        self.scaduti: deque = deque(maxlen=20)
        self._task: dict[str, asyncio.Task] = {}

    def _salva(self) -> None:
        self.store.save({"attivi": list(self.timer.values()), "scaduti": list(self.scaduti)})

    def avvia(self) -> None:
        dati = self.store.load()
        if not isinstance(dati, dict):
            dati = {}
        self.scaduti.extend(t for t in dati.get("scaduti") or [] if _voce_valida(t))
        adesso = time.time()
        for t in dati.get("attivi") or []:
            if not _voce_valida(t):  # file modificato a mano o scritto a metà: gli altri timer restano validi
                logger.warning(f"[timer] voce non valida ignorata: {str(t)[:120]}")
                continue
            if t["fine"] > adesso - 300:  # recupera anche quelli scaduti da poco (server spento)
                self.timer[t["id"]] = t
                self._programma(t)
            else:
                t["nota"] = "scaduto mentre il server era spento"
                self.scaduti.append(t)
        self._salva()
        if self.timer:
            logger.info(f"Ripristinati {len(self.timer)} timer")

    def ferma(self) -> None:
        for task in self._task.values():
            task.cancel()
        self._task.clear()

    def _programma(self, t: dict) -> None:
        self._task[t["id"]] = asyncio.get_running_loop().create_task(self._attendi(t["id"]))

    async def _attendi(self, tid: str) -> None:
        try:
            while True:
                t = self.timer.get(tid)
                if t is None:
                    return
                rimanente = t["fine"] - time.time()
                if rimanente <= 0:
                    if await self._ancora_sull_echo(t):
                        continue
                    if self.timer.get(tid) is not t:  # annullato durante il controllo
                        return
                    break
                await asyncio.sleep(min(rimanente, 30))
            await self._scatta(tid)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"Errore timer {tid}: {e}")

    async def _ancora_sull_echo(self, t: dict) -> bool:
        """True se il timer sull'Echo non è finito: allungato o messo in pausa a voce. Aggiorna la scadenza."""
        if t["tipo"] != "timer" or not t.get("echo_id"):
            return False
        try:
            r = await echo_bridge.richiesta("/api/timers", {"action": "list", "echo": t["echo"]}, metodo="GET")
        except echo_bridge.BridgeError:
            return False
        for x in r.get("timers") or []:
            if str(x.get("id")) == str(t["echo_id"]) and int(x.get("seconds_left") or 0) > 2:
                self._allinea(t, x)
                self._salva()
                return True
        return False

    @staticmethod
    def _allinea(t: dict, voce_echo: dict) -> bool:
        """Porta sul timer la scadenza e la pausa che ha sull'Echo; True se è cambiato qualcosa."""
        mancano, in_pausa = voce_echo.get("seconds_left"), voce_echo.get("active") is False
        if not isinstance(mancano, int | float):
            return False
        # in pausa la scadenza si sposta di continuo: a ogni controllo riparte da adesso
        cambiato = in_pausa or bool(t.get("in_pausa")) or abs(t["fine"] - time.time() - mancano) > 3
        if cambiato:
            t["fine"], t["in_pausa"] = time.time() + mancano, in_pausa
        return cambiato

    async def _scatta(self, tid: str) -> None:
        t = self.timer.pop(tid, None)
        self._task.pop(tid, None)
        if t is None:
            return
        t["scattato"] = now().isoformat(timespec="seconds")
        self.scaduti.append(t)
        self._salva()
        tipo = "La sveglia" if t["tipo"] == "sveglia" else "Il timer"
        msg = f"{tipo} {('«' + t['etichetta'] + '» ') if t['etichetta'] else ''}è scaduto!"
        if t["tipo"] == "timer":
            msg += f" (durata {fmt_durata(t['durata'])})"
        logger.info(f"{msg}")
        await self._notifica(t, msg)

    async def _notifica(self, t: dict, msg: str) -> None:
        """Se il timer suona già sull'Echo non serve altro; altrimenti lo annuncia a voce."""
        if echo_bridge.attivo() and not t.get("echo_id"):
            await echo_bridge.annuncia(msg.replace("«", "").replace("»", ""), t.get("echo", ""))

    def crea(self, secondi: int, etichetta: str, tipo: str, fine: float | None = None) -> dict:
        if len(self.timer) >= 50:
            raise UserError("Troppi timer attivi (max 50).")
        t = {
            "id": secrets.token_hex(2),
            "etichetta": etichetta.strip()[:80],
            "tipo": tipo,
            "durata": secondi,
            "creato": time.time(),
            "fine": fine if fine is not None else time.time() + secondi,
        }
        while t["id"] in self.timer:
            t["id"] = secrets.token_hex(2)
        self.timer[t["id"]] = t
        self._salva()
        self._programma(t)
        return t

    def trova(self, chiave: str, tipi: set[str]) -> list[dict]:
        """Timer e sveglie da annullare: tutti quelli dei tipi indicati, oppure per id o etichetta."""
        if tipi:
            return [t for t in self.timer.values() if t["tipo"] in tipi]
        return [
            t
            for t in self.timer.values()
            if t["id"] == chiave or (t["etichetta"] and normalizza(t["etichetta"]) == normalizza(chiave))
        ]

    def togli(self, eliminati: list[dict]) -> None:
        for t in eliminati:
            self.timer.pop(t["id"], None)
            task = self._task.pop(t["id"], None)
            if task:
                task.cancel()
        if eliminati:
            self._salva()

    async def registra_echo(self, t: dict, echo: str = "") -> str:
        """Registra il timer/sveglia anche sull'Echo; ritorna una nota per la risposta ('' se tutto ok)."""
        if not echo_bridge.attivo():
            return ""
        nome = t["etichetta"] or ("Sveglia" if t["tipo"] == "sveglia" else "")
        echo = echo_bridge.echo_predefinito(echo)
        try:
            if t["tipo"] == "sveglia":
                fine = datetime.fromtimestamp(t["fine"], TZ)
                r = await echo_bridge.richiesta(
                    "/api/alarms",
                    {"action": "set", "time": f"{fine:%H:%M}", "date": f"{fine:%Y-%m-%d}", "name": nome, "echo": echo},
                )
                voci = r.get("alarms") or []
            else:
                secondi = max(1, int(round(t["fine"] - time.time())))
                r = await echo_bridge.richiesta(
                    "/api/timers", {"action": "start", "seconds": secondi, "name": nome, "echo": echo}
                )
                voci = r.get("timers") or []
        except echo_bridge.BridgeError as e:
            logger.warning(f"[timer] registrazione sull'Echo non riuscita: {e}")
            return f"(non registrato sull'Echo: {e}; alla scadenza provo ad annunciarlo)"
        t["echo"] = r.get("echo", echo)
        t["echo_id"] = voci[0].get("id") if voci else None
        if self.timer.get(t["id"]) is t:
            self._salva()
        return f"Sull'Echo {t['echo']}." if t["echo"] else ""

    def riconcilia(self, stato: dict[str, dict]) -> list[dict]:
        """Toglie i timer e le sveglie che sull'Echo non esistono più (es. annullati a voce): l'Echo fa fede."""
        tolti, cambiati = [], False
        for t in list(self.timer.values()):
            echo = t.get("echo")
            if not t.get("echo_id") or echo not in stato:
                continue
            campo = "alarms" if t["tipo"] == "sveglia" else "timers"
            sull_echo = {str(x.get("id")): x for x in stato[echo].get(campo, [])}
            if t["tipo"] == "timer" and str(t["echo_id"]) in sull_echo:
                cambiati = self._allinea(t, sull_echo[str(t["echo_id"])]) or cambiati
            # negli ultimi secondi può mancare solo perché sta scadendo
            if str(t["echo_id"]) not in sull_echo and t["fine"] >= time.time() + 5:
                self.timer.pop(t["id"], None)
                task = self._task.pop(t["id"], None)
                if task:
                    task.cancel()
                tolti.append(t)
        if tolti:
            logger.info(f"[timer] {len(tolti)} timer/sveglie non più presenti sull'Echo: tolti anche qui")
        if tolti or cambiati:
            self._salva()
        return tolti

    async def annulla_echo(self, t: dict) -> str:
        """Annulla il timer o la sveglia sull'Echo; ritorna il motivo se non ci riesce ('' = annullato)."""
        if not t.get("echo_id") or not echo_bridge.attivo():
            return ""
        return await _annulla_sul_bridge(t["tipo"], t["echo_id"], t.get("echo", ""))


TIMER = GestoreTimer()


async def _stato_bridge() -> dict[str, dict] | None:
    """Timer e sveglie di tutti gli Echo: {echo: {"timers": [...], "alarms": [...]}}. None se il bridge non risponde."""
    if not echo_bridge.attivo():
        return None
    try:
        timer = await echo_bridge.richiesta("/api/timers", {"action": "list", "echo": "all"}, metodo="GET")
        sveglie = await echo_bridge.richiesta("/api/alarms", {"action": "list", "echo": "all"}, metodo="GET")
    except echo_bridge.BridgeError as e:
        logger.warning(f"[timer] stato del bridge non leggibile: {e}")
        return None
    stato: dict[str, dict] = {}
    for risposta, campo in ((timer, "timers"), (sveglie, "alarms")):
        for voce in risposta.get("results") or [risposta]:
            if "error" not in voce and voce.get("echo"):
                stato.setdefault(voce["echo"], {"timers": [], "alarms": []})[campo] = voce.get(campo) or []
    return stato


def _giorni_bridge(giorni: str) -> str:
    g = normalizza(giorni)
    return GIORNI_RIPETIZIONE.get(g, giorni.strip())


def _descr_timer(t: dict) -> str:
    rim = t["fine"] - time.time()
    fine = datetime.fromtimestamp(t["fine"], TZ)
    nome = f"«{t['etichetta']}» " if t["etichetta"] else ""
    if t["tipo"] == "sveglia":
        giorno = f"{GIORNI[fine.weekday()]} {fine:%d/%m}"
        return f"[{t['id']}] Sveglia {nome}alle {fine:%H:%M} di {giorno} (tra {fmt_durata(rim)})"
    if t.get("in_pausa"):
        return f"[{t['id']}] Timer {nome}di {fmt_durata(t['durata'])}: in pausa, mancano {fmt_durata(rim)}"
    return (
        f"[{t['id']}] Timer {nome}di {fmt_durata(t['durata'])}: mancano {fmt_durata(rim)} (scade alle {fine:%H:%M:%S})"
    )


@tool(
    "timer_imposta",
    title="Imposta timer o sveglia",
    description=(
        "Imposta un timer (parametro 'durata', es. '10m', '1h30m', '45 secondi', '2 ore e 15 minuti'; un numero "
        "senza unità = minuti) OPPURE una sveglia/promemoria a un orario (parametro 'orario', es. '07:30', "
        "'domani 9:00', '2026-12-24 18:00'). Supporta più timer contemporanei: usa 'etichetta' per distinguerli "
        "(es. 'pasta'). Alla scadenza l'Echo suona con la sua suoneria. "
        "'giorni' rende la sveglia ricorrente sull'Echo ('feriali', 'weekend', "
        "'tutti' o 'lun,mer,ven'). 'echo': su quale Echo (vuoto = quello che ha ricevuto la richiesta)."
    ),
    group="timer",
    annunci=[
        "Imposto il timer…",
        "Accendo il timer…",
        "Programmo il timer…",
        "Preparo il timer…",
        "Imposto la sveglia…",
    ],
)
async def timer_imposta(
    durata: str = "", etichetta: str = "", orario: str = "", giorni: str = "", echo: str = ""
) -> str:
    if giorni.strip():
        ora = _parse_ora(orario) if orario.strip() else None
        if ora is None:
            raise UserError("Per una sveglia ricorrente indica solo l'ora (es. orario='07:00', giorni='feriali').")
        try:
            r = await echo_bridge.richiesta(
                "/api/alarms",
                {
                    "action": "set",
                    "time": f"{ora[0]:02d}:{ora[1]:02d}",
                    "days": _giorni_bridge(giorni),
                    "name": etichetta.strip() or "Sveglia",
                    "echo": echo_bridge.echo_predefinito(echo),
                },
            )
        except echo_bridge.BridgeError as e:
            raise UserError(str(e)) from e
        a = (r.get("alarms") or [{}])[0]
        return (
            f"Sveglia ricorrente «{a.get('name', etichetta)}» alle {a.get('time')} ({_descr_giorni(a.get('days'))}) "
            f"sull'Echo {r.get('echo', '')}. Prossima: {a.get('next', '?')}."
        )
    if orario.strip():
        dt, ha_ora = parse_data_ora(orario, futuro=True)  # solo l'ora: la prossima occorrenza
        if not ha_ora:
            raise UserError("Per la sveglia indica anche l'ora (es. 'domani 7:30').")
        if dt <= now():
            raise UserError(f"L'orario {fmt_dt(dt)} è già passato.")
        sec = int((dt - now()).total_seconds())
        t = TIMER.crea(sec, etichetta, "sveglia", fine=dt.timestamp())
    elif durata.strip():
        sec = parse_durata(durata)
        if sec < 1 or sec > 7 * 86400:
            raise UserError("La durata deve essere tra 1 secondo e 7 giorni.")
        t = TIMER.crea(sec, etichetta, "timer")
    else:
        raise UserError("Indica 'durata' (es. '10m') oppure 'orario' (es. '07:30').")
    nota = await TIMER.registra_echo(t, echo)
    altri = len(TIMER.timer) - 1
    return (
        "Impostato: "
        + _descr_timer(t)
        + (f" {nota}" if nota else "")
        + (f"\n(altri timer attivi: {altri})" if altri else "")
    )


def _descr_giorni(giorni) -> str:
    if isinstance(giorni, list | tuple):
        return ", ".join(str(g) for g in giorni)
    return str(giorni or "")


def _voci_solo_echo(stato: dict[str, dict]) -> list[tuple[str, str, dict]]:
    """Timer e sveglie presenti sull'Echo ma non in questo server (es. sveglie ricorrenti): (echo, tipo, voce)."""
    noti = {str(t.get("echo_id")) for t in TIMER.timer.values() if t.get("echo_id")}
    voci = []
    for echo, dati in stato.items():
        voci += [(echo, "timer", x) for x in dati.get("timers", []) if str(x.get("id")) not in noti]
        voci += [(echo, "sveglia", x) for x in dati.get("alarms", []) if str(x.get("id")) not in noti]
    return voci


def _descr_voce_echo(echo: str, tipo: str, x: dict) -> str:
    nome = f"«{x.get('name')}» " if x.get("name") else ""
    if tipo == "timer":
        return f"- [{x.get('id')}] Timer {nome}sull'Echo {echo}: mancano {fmt_durata(int(x.get('seconds_left') or 0))}"
    giorni = f" ({_descr_giorni(x.get('days'))})" if x.get("days") else ""
    return f"- [{x.get('id')}] Sveglia {nome}alle {x.get('time')}{giorni} sull'Echo {echo}, prossima {x.get('next')}"


async def _lista_timer() -> str:
    stato = await _stato_bridge()
    tolti = TIMER.riconcilia(stato) if stato is not None else []
    attivi = sorted(TIMER.timer.values(), key=lambda t: t["fine"])
    righe = [f"Timer/sveglie attivi: {len(attivi)}"]
    righe.extend(_descr_timer(t) for t in attivi)
    if stato is not None:
        altri = _voci_solo_echo(stato)
        if altri:
            righe.append("\nSugli Echo (anche ricorrenti):")
            righe.extend(_descr_voce_echo(*v) for v in altri)
    elif echo_bridge.attivo():
        righe.append("\n(Bridge Echo non raggiungibile: elenco solo di questo server)")
    if tolti:
        righe.append("\nAnnullati direttamente sull'Echo: " + ", ".join(t["etichetta"] or t["id"] for t in tolti))
    recenti = [t for t in TIMER.scaduti if t.get("fine", 0) > time.time() - 6 * 3600]
    if recenti:
        righe.append("\nScaduti nelle ultime 6 ore:")
        for t in recenti[-10:]:
            nome = f"«{t['etichetta']}» " if t["etichetta"] else ""
            righe.append(
                f"- {t['tipo']} {nome}scaduto alle {datetime.fromtimestamp(t['fine'], TZ):%H:%M}"
                + (f" ({t['nota']})" if t.get("nota") else "")
            )
    return "\n".join(righe)


async def _annulla_sul_bridge(tipo: str, id_echo: str, echo: str) -> str:
    """Annulla sull'Echo; '' se riuscito o se là non c'è più, altrimenti il motivo."""
    percorso = "/api/alarms" if tipo == "sveglia" else "/api/timers"
    try:
        await echo_bridge.richiesta(percorso, {"action": "cancel", "name": id_echo, "echo": echo})
    except echo_bridge.BridgeError as e:
        if e.codice in (400, 404):  # il bridge risponde che non esiste: già annullato o già suonato
            return ""
        logger.warning(f"[timer] annullamento sull'Echo non riuscito: {e}")
        return str(e)
    return ""


_TUTTI_I_TIMER = {"tutti", "all", "*", "timer", "tutti i timer", "i timer"}
_TUTTE_LE_SVEGLIE = {"tutte", "sveglie", "tutte le sveglie", "le sveglie"}
_TUTTO = {"tutto", "timer e sveglie", "tutti i timer e le sveglie", "tutti i timer e tutte le sveglie"}


async def _annulla_timer(id_o_etichetta: str) -> str:
    chiave = id_o_etichetta.strip()
    if not chiave:
        raise UserError("Indica l'id o l'etichetta del timer da annullare (vedi azione 'lista'), oppure 'tutti'.")
    n = normalizza(chiave) or chiave
    # "tutti i timer" non deve togliere anche la sveglia di domattina
    tipi = {"timer", "sveglia"} if n in _TUTTO else {"timer"} if n in _TUTTI_I_TIMER else set()
    tipi = tipi or ({"sveglia"} if n in _TUTTE_LE_SVEGLIE else set())
    if tipi and not TIMER.trova(chiave, tipi) and TIMER.trova(chiave, set()):
        tipi = set()  # un timer che si chiama proprio così
    stato = await _stato_bridge()
    if stato is not None:
        TIMER.riconcilia(stato)
    solo_echo = _voci_solo_echo(stato or {})  # prima di annullare quelli del server, che sono anche sull'Echo
    fatti, falliti = [], []
    eliminati = []
    for t in TIMER.trova(chiave, tipi):
        errore = await TIMER.annulla_echo(t)
        if errore:  # resta anche qui: sull'Echo suonerà
            falliti.append((_descr_timer(t), errore))
        else:
            eliminati.append(t)
            fatti.append(_descr_timer(t))
    TIMER.togli(eliminati)
    for echo, tipo, x in solo_echo:
        corrisponde = n in (normalizza(str(x.get("id", ""))), normalizza(x.get("name") or ""))
        if tipo in tipi or (corrisponde and not tipi):
            errore = await _annulla_sul_bridge(tipo, x["id"], echo)
            riga = _descr_voce_echo(echo, tipo, x).lstrip("- ")
            if errore:
                falliti.append((riga, errore))
            else:
                fatti.append(riga)
    righe = ["Annullati:", *fatti] if fatti else []
    if falliti:
        righe += [f"NON annullati, suoneranno ancora ({falliti[0][1]}):", *(d for d, _ in falliti)]
    if not righe:
        sveglie = [t for t in TIMER.timer.values() if t["tipo"] == "sveglia"]
        if tipi == {"timer"} and sveglie:
            raise UserError(
                f"Nessun timer attivo. Le sveglie ({len(sveglie)}) restano: per annullarle indica 'sveglie' o "
                "l'etichetta."
            )
        raise UserError(f"Nessun timer o sveglia corrisponde a '{id_o_etichetta}'. Usa l'azione 'lista'.")
    return "\n".join(righe)


@tool(
    "timer_gestisci",
    title="Gestisci timer e sveglie",
    group="timer",
    description=(
        "Timer e sveglie già impostati. azione='lista': quelli attivi con il tempo rimanente (anche le sveglie "
        "ricorrenti degli Echo) e quelli scaduti di recente, per 'quanto manca al timer?'. azione='annulla': "
        "annulla per id o etichetta ('id_o_etichetta'), oppure tutti i timer con 'tutti'."
    ),
    destructive=True,
    annunci=[
        "Controllo i timer…",
        "Vedo i timer attivi…",
        "Verifico le sveglie…",
        "Guardo cosa è programmato…",
        "Mi occupo dei timer…",
    ],
)
async def timer_gestisci(azione: Literal["lista", "annulla"] = "lista", id_o_etichetta: str = "") -> str:
    if azione == "annulla":
        return await _annulla_timer(id_o_etichetta)
    return await _lista_timer()
