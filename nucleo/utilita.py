"""Utilità comuni: date e durate in italiano, formattazione, archivio JSON."""

import contextlib
import json
import os
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from nucleo.configurazione import TZ, logger
from nucleo.server import UserError

GIORNI = ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]
GIORNI_BREVI = ["lun", "mar", "mer", "gio", "ven", "sab", "dom"]
MESI = [
    "gennaio",
    "febbraio",
    "marzo",
    "aprile",
    "maggio",
    "giugno",
    "luglio",
    "agosto",
    "settembre",
    "ottobre",
    "novembre",
    "dicembre",
]


def now() -> datetime:
    return datetime.now(TZ)


def tronca(testo: str, limite: int, coda: int = 0) -> str:
    """Tronca mantenendo inizio (e opzionalmente fine) del testo."""
    if len(testo) <= limite:
        return testo
    if coda:
        testa = limite - coda
        omessi = len(testo) - testa - coda
        return f"{testo[:testa]}\n\n[... {omessi} caratteri omessi ...]\n\n{testo[-coda:]}"
    return testo[:limite] + f"\n[... troncato, {len(testo) - limite} caratteri omessi ...]"


def senza_accenti(s: str) -> str:
    return unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()


def normalizza(s: str) -> str:
    """minuscolo, senza accenti, separatori -> spazio."""
    return re.sub(r"[\s_.\-/]+", " ", senza_accenti(s)).strip()


def fmt_durata(secondi: float) -> str:
    secondi = int(round(max(0, secondi)))
    g, r = divmod(secondi, 86400)
    h, r = divmod(r, 3600)
    m, s = divmod(r, 60)
    parti = []
    if g:
        parti.append(f"{g} g")
    if h:
        parti.append(f"{h} h")
    if m:
        parti.append(f"{m} min")
    if s or not parti:
        parti.append(f"{s} s")
    return " ".join(parti)


def fmt_dt(dt: datetime, con_giorno: bool = True) -> str:
    dt = dt.astimezone(TZ)
    base = dt.strftime("%d/%m/%Y %H:%M")
    return f"{GIORNI[dt.weekday()]} {base}" if con_giorno else base


def fa_quanto(dt: datetime) -> str:
    delta = (now() - dt).total_seconds()
    if delta < 0:
        return f"tra {fmt_durata(-delta)}"
    if delta < 60:
        return "pochi secondi fa"
    return f"{fmt_durata(delta - delta % 60)} fa"


class JsonStore:
    """Piccolo archivio JSON con scrittura atomica e thread-safe."""

    def __init__(self, path: Path, default: Any):
        self.path = path
        self.default = default
        self.lock = threading.RLock()

    def load(self) -> Any:
        with self.lock:
            try:
                return json.loads(self.path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return json.loads(json.dumps(self.default))
            except OSError:
                raise  # errore di lettura (permessi, disco): il file può essere buono, non va messo da parte
            except Exception as e:
                logger.error(f"File {self.path} corrotto ({e}): ne salvo una copia e riparto vuoto")
                with contextlib.suppress(Exception):
                    self.path.rename(self.path.with_suffix(f".corrotto-{int(time.time())}"))
                return json.loads(json.dumps(self.default))

    def save(self, data: Any) -> None:
        with self.lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)


# --- Parsing di date/ore e durate in italiano --------------------------------
def _numeri_in_lettere() -> dict[str, str]:
    """'zero'..'cinquantanove' -> cifre (senza accenti); 'un', 'una' e 'uno' si trattano a parte."""
    unita = ["", "uno", "due", "tre", "quattro", "cinque", "sei", "sette", "otto", "nove"]
    fino_a_19 = "dieci undici dodici tredici quattordici quindici sedici diciassette diciotto diciannove".split()
    numeri = {"zero": "0"}
    numeri.update({n: str(i) for i, n in enumerate(unita) if i > 1})
    numeri.update({n: str(i) for i, n in enumerate(fino_a_19, 10)})
    for i, decina in enumerate(["venti", "trenta", "quaranta", "cinquanta"], 2):
        numeri[decina] = str(i * 10)
        for j in range(1, 10):  # ventuno, ventotto: la decina perde la vocale finale
            numeri[(decina[:-1] if j in (1, 8) else decina) + unita[j]] = str(i * 10 + j)
    return numeri


_NUMERI = _numeri_in_lettere()
_RE_NUMERI = re.compile(rf"\b({'|'.join(sorted(_NUMERI, key=len, reverse=True))})\b")


def in_cifre(s: str) -> str:
    return _RE_NUMERI.sub(lambda m: _NUMERI[m.group(1)], s)


_RE_PARTE_GIORNO = re.compile(r"\b(?:(?:di|del|della|nel|in)\s+)?(mattina|mattino|pomeriggio|sera|notte)\b")
_RE_ORA = re.compile(r"^(\d{1,2})(?:[:.](\d{1,2}))?(?:[:.](\d{2}))?(?: e (\d{1,2}))?$")
_FRAZIONI_ORA = {" e mezza": 30, " e mezzo": 30, " e un quarto": 15, " e 3 quarti": 45, " meno un quarto": -15}


@dataclass
class _Ora:
    """Un'ora del giorno. giorni=1 per la mezzanotte, che chiude il giorno indicato."""

    h: int
    mi: int = 0
    se: int = 0
    giorni: int = 0


def _analizza_ora(s: str, parte: str = "") -> _Ora | None:
    """'15:30', '20.30', '7 e mezza', '8 meno un quarto', 'mezzogiorno', '8' con parte='sera' -> ora; None = no."""
    s = re.sub(r"\b(alle|all|ore|dalle|le|verso|a|h)\b", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    scarto = 0
    for testo, minuti in _FRAZIONI_ORA.items():
        if s.endswith(testo):
            s, scarto = s[: -len(testo)].strip(), minuti
            break
    if s == "mezzogiorno":
        ora = _Ora(12)
    elif s == "mezzanotte":
        ora = _Ora(0, giorni=1)
    else:
        m = _RE_ORA.match("1" if s in ("una", "l una") else s)
        if not m or (m.group(4) and m.group(2)):
            return None
        ora = _Ora(int(m.group(1)), int(m.group(2) or m.group(4) or 0), int(m.group(3) or 0))
        if ora.h > 23 or ora.mi > 59 or ora.se > 59 or (scarto and ora.mi):
            return None
        if (parte == "pomeriggio" and ora.h < 8) or (parte == "sera" and 4 <= ora.h < 12):
            ora.h += 12
        elif parte == "notte" and 8 <= ora.h < 12:
            ora.h += 12
        elif parte in ("sera", "notte") and ora.h == 12:
            ora = _Ora(0, ora.mi, ora.se, 1)
    if scarto:
        minuti = ora.h * 60 + ora.mi + scarto
        if minuti < 0:  # mezzanotte meno un quarto
            minuti, ora.giorni = minuti + 1440, 0
        ora.h, ora.mi = divmod(minuti, 60)
    return ora


def _senza_ornamenti(testo: str) -> str:
    low = in_cifre(senza_accenti(testo).replace(",", " ").replace("'", " "))
    return re.sub(r"\s+", " ", low).strip()


def _togli_parte_giorno(s: str) -> tuple[str, str]:
    m = _RE_PARTE_GIORNO.search(s)
    if not m:
        return s, ""
    parte = "mattina" if m.group(1) == "mattino" else m.group(1)
    return re.sub(r"\s+", " ", s[: m.start()] + " " + s[m.end() :]).strip(), parte


def _parse_ora(s: str) -> tuple[int, int, int] | None:
    """(ore, minuti, secondi) se il testo è solo un'ora ('7:30', 'alle 8 di sera', 'mezzogiorno'); altrimenti None."""
    ora = _analizza_ora(*_togli_parte_giorno(_senza_ornamenti(s)))
    return (ora.h, ora.mi, ora.se) if ora else None


_RELATIVI = {"oggi": 0, "stamattina": 0, "stamani": 0, "stasera": 0, "stanotte": 0, "domani": 1, "dopodomani": 2}
_RELATIVI["ieri"] = -1
_RE_RELATIVI = re.compile(r"\b(dopodomani|stamattina|stamani|stasera|stanotte|domani|oggi|ieri)\b")
_RE_GIORNI = re.compile(
    r"\b(prossim[oa] )?(lun(?:edi)?|mar(?:tedi)?|mer(?:coledi)?|gio(?:vedi)?|ven(?:erdi)?|sab(?:ato)?|dom(?:enica)?)\b"
    r"((?: della| la)? (?:settimana prossima|prossima settimana)| prossim[oa])?"
)
_RE_DATA = re.compile(r"\b(\d{1,2})[/\-](\d{1,2})(?:[/\-](\d{4}|\d{2}))?\b")
_RE_DATA_MESE = re.compile(
    rf"\b(\d{{1,2}}|primo) (?:di )?({'|'.join(f'{m[:3]}(?:{m[3:]})?' for m in MESI)})\b(?:(?: del)? (\d{{4}})\b)?"
)
_RE_GIORNO_MESE = re.compile(r"^(?:il|giorno|il giorno) (\d{1,2})\b(?![:.]\d)")


@dataclass
class _DataOra:
    giorno: date | None = None
    ora: _Ora | None = None
    parte: str = ""  # mattina, pomeriggio, sera, notte
    parola: str = ""  # 'stanotte', 'domani'...
    settimanale: bool = False  # indicato solo con il giorno della settimana
    esatto: datetime | None = None  # data e ora già complete (ISO, 'tra 2 ore')


def _data(anno: int | None, mese: int, giorno: int, rif: date, testo: str, passato: bool) -> date:
    """La data indicata; senza anno la prossima occorrenza (da ieri in poi) o, con passato=True, l'ultima."""
    if anno is not None:
        try:
            return date(anno + 2000 if anno < 100 else anno, mese, giorno)
        except ValueError as e:
            raise UserError(f"Data non valida '{testo}': {e}")
    for n in range(9):  # il 29 febbraio c'è ogni 4 anni (8 a cavallo del 2100)
        with contextlib.suppress(ValueError):
            d = date(rif.year - n if passato else rif.year + n, mese, giorno)
            if (d <= rif) if passato else (d >= rif - timedelta(days=1)):
                return d
    raise UserError(f"Data non valida '{testo}'.")


def _trova_giorno(s: str, rif: datetime, r: _DataOra, testo: str, passato: bool) -> str:
    """Cerca nel testo il giorno (parola, giorno della settimana, data) e lo toglie; ritorna quello che resta."""
    oggi = rif.date()

    def togli(m: re.Match) -> str:
        return re.sub(r"\s+", " ", s[: m.start()] + " " + s[m.end() :]).strip()

    m = _RE_RELATIVI.search(s)
    if m:
        r.parola = m.group(1)
        r.giorno = oggi + timedelta(days=_RELATIVI[r.parola])
        return togli(m)
    m = _RE_GIORNI.search(s)
    if m:
        i = ["lun", "mar", "mer", "gio", "ven", "sab", "dom"].index(m.group(2)[:3])
        diff = (i - rif.weekday()) % 7
        if "settimana" in (m.group(3) or ""):
            diff = 7 - rif.weekday() + i
        elif diff == 0 and (m.group(1) or m.group(3)):
            diff = 7
        elif diff and passato:
            diff -= 7
        r.giorno, r.settimanale = oggi + timedelta(days=diff), True
        s = togli(m)  # può seguire la data: 'lunedì 28 dicembre'
    m = _RE_DATA_MESE.search(s)
    if m:
        mese = next(i for i, n in enumerate(MESI, 1) if n[:3] == m.group(2)[:3])
        numero = 1 if m.group(1) == "primo" else int(m.group(1))
        anno = int(m.group(3)) if m.group(3) else None
        r.giorno, r.settimanale = _data(anno, mese, numero, oggi, testo, passato), False
        return togli(m)
    m = _RE_DATA.search(s)
    if m:
        anno = int(m.group(3)) if m.group(3) else None
        r.giorno, r.settimanale = _data(anno, int(m.group(2)), int(m.group(1)), oggi, testo, passato), False
        return togli(m)
    if r.giorno is None:
        m = _RE_GIORNO_MESE.search(s)
        if m:  # 'il 18 alle 10': il prossimo giorno 18
            for k in range(12):
                mese = (oggi.month - 1 + k) % 12 + 1
                with contextlib.suppress(ValueError):
                    d = date(oggi.year + (oggi.month - 1 + k) // 12, mese, int(m.group(1)))
                    if d >= oggi:
                        r.giorno = d
                        return togli(m)
        m = re.search(r"\b(?:la )?(?:settimana prossima|prossima settimana)\b", s)
        if m:
            r.giorno = oggi + timedelta(days=7)
            return togli(m)
    return s


def _analizza_data_ora(testo: str, rif: datetime, passato: bool = False) -> _DataOra:
    errore = UserError(
        f"Non riesco a interpretare '{testo}'. Usa ad es. '2026-11-18 15:30', '18/11/2026 15:30', 'domani 9:00'."
    )
    s = str(testo).strip()
    r = _DataOra()
    try:  # ISO 8601
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        dt = (dt if dt.tzinfo else dt.replace(tzinfo=TZ)).astimezone(TZ)
        r.giorno = dt.date()
        if re.search(r"\d[T ]\d", s):
            r.esatto, r.ora = dt, _Ora(dt.hour, dt.minute, dt.second)
        return r
    except ValueError:
        pass
    low = _senza_ornamenti(s).replace("dopo domani", "dopodomani")

    m = re.match(r"^(?:tra|fra) (.+?)(?: (?:alle|all) (.+))?$", low)
    if m:
        try:
            secondi = parse_durata(m.group(1))
        except UserError:
            raise errore from None
        # 'tra 2 ore' = tempo trascorso davvero, anche se nel frattempo cambia l'ora legale
        r.esatto = (rif.astimezone(UTC) + timedelta(seconds=secondi)).astimezone(TZ)
        if secondi % 86400:
            if m.group(2):
                raise errore
            r.giorno, r.ora = r.esatto.date(), _Ora(r.esatto.hour, r.esatto.minute, r.esatto.second)
            return r
        r.giorno, r.esatto = rif.date() + timedelta(days=secondi // 86400), None
        if m.group(2):
            r.ora = _analizza_ora(*_togli_parte_giorno(m.group(2)))
            if r.ora is None:
                raise errore
        return r

    resto = _trova_giorno(low, rif, r, testo, passato)
    resto, r.parte = _togli_parte_giorno(resto)
    implicita = {"stasera": "sera", "stanotte": "notte", "stamattina": "mattina", "stamani": "mattina"}.get(r.parola)
    r.parte = r.parte or implicita or ""
    resto = re.sub(r"^(?:il|di|del|la|per|in)\b|\b(?:il|di|del|la|per|in|a)$", " ", resto).strip()
    if resto:
        r.ora = _analizza_ora(resto, r.parte)
        if r.ora is None:
            raise errore
    elif r.giorno is None:
        raise errore
    elif r.parte and not implicita:
        raise UserError(f"Indica anche l'ora (es. '{testo} alle {'9' if r.parte == 'mattina' else '8'}').")
    return r


def solo_ora(testo: str) -> bool:
    """True se il testo indica un'ora ma non il giorno ('17:00', 'alle 8 di sera')."""
    return bool(str(testo).strip()) and _analizza_data_ora(testo, now()).giorno is None


def parse_data_ora(
    testo: str, *, riferimento: datetime | None = None, futuro: bool = False, passato: bool = False
) -> tuple[datetime, bool]:
    """
    Interpreta date/ore in formati comuni. Ritorna (datetime aware, ha_orario).
    Esempi: "2026-11-18 15:30", "2026-11-18T15:30:00+01:00", "18/11/2026 15:30", "18/11", "18 novembre alle 9",
            "oggi", "domani 9:00", "domani sera alle 8", "stasera alle 8", "dopodomani alle 18", "venerdì 20:30",
            "sabato prossimo", "15:00", "alle 7 e mezza", "mezzogiorno", "tra 2 ore", "tra 3 giorni alle 10".
    Con futuro=True (timer, eventi, azioni programmate) un'ora già passata indica l'occorrenza successiva: solo
    l'ora -> domani, 'stanotte alle 2' -> la notte che viene, 'sabato alle 9' detto sabato sera -> sabato prossimo.
    Con passato=True (storico) '24/12' e 'lunedì' indicano l'ultima occorrenza invece della prossima.
    """
    if not testo or not str(testo).strip():
        raise UserError("Data/ora mancante.")
    rif = (riferimento or now()).astimezone(TZ)
    r = _analizza_data_ora(testo, rif, passato)
    if r.esatto is not None:
        return r.esatto, True
    ora = r.ora or _Ora(0)
    giorno = r.giorno or rif.date()
    if ora.giorni and (r.giorno is not None or futuro):
        giorno += timedelta(days=ora.giorni)
    dt = datetime(giorno.year, giorno.month, giorno.day, ora.h, ora.mi, ora.se, tzinfo=TZ)
    if futuro and r.ora and dt <= rif:
        if r.giorno is None or (r.parola == "stanotte" and ora.h < 12):
            giorni = 1
        else:
            giorni = 7 if r.settimanale else 0
        dt += timedelta(days=giorni)
    return dt, r.ora is not None


_RE_DURATA = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(settimane|settimana|giorni|giorno|gg|g|d|ore|ora|hours|hour|hrs|hr|h|minuti|minuto|mins|"
    r"min|m|secondi|secondo|secs|sec|s)(?![a-z])",
    re.I,
)
_UNITA = {
    "settimane": 604800,
    "settimana": 604800,
    "giorni": 86400,
    "giorno": 86400,
    "gg": 86400,
    "g": 86400,
    "d": 86400,
    "ore": 3600,
    "ora": 3600,
    "hours": 3600,
    "hour": 3600,
    "hrs": 3600,
    "hr": 3600,
    "h": 3600,
    "minuti": 60,
    "minuto": 60,
    "mins": 60,
    "min": 60,
    "m": 60,
    "secondi": 1,
    "secondo": 1,
    "secs": 1,
    "sec": 1,
    "s": 1,
}
# Forme parlate riportate a numeri e unità; l'ordine conta
_DURATE_PARLATE = [
    (r"\b(?:un )?paio (?:di|d) ", "2 "),
    (r"\b3 quarti (?:d|di) ora\b", "45 minuti"),
    (r"\b(?:un )?quarto (?:d|di) ora\b", "15 minuti"),
    (r"\b(?:mezz|mezza) ora\b|\bmezzora\b", "30 minuti"),
    (r"\bmezzo minuto\b", "30 secondi"),
    (r"\b(?:un|una|uno) (ora|minuto|secondo|giorno|settimana)\b", r"1 \1"),
    (r"\b(ore|ora|h) e mezz[ao]\b", r"\1 30 minuti"),
    (r"\b(ore|ora|h) e (?:un )?quarto\b", r"\1 15 minuti"),
    (r"\b(ore|ora|h) e 3 quarti\b", r"\1 45 minuti"),
    (r"\b(minuti|minuto|min) e mezzo\b", r"\1 30 secondi"),
    (r"\b(giorni|giorno) e mezzo\b", r"\1 12 ore"),
    (r"(\d ?(?:ore|ora|h))(?: e)? ?(\d{1,2})$", r"\1 \2 minuti"),  # '1h30', '2 ore e 15'
]


def parse_durata(testo: str) -> int:
    """'10m', '1h30m', '1 ora e 15 minuti', "un'ora e mezza", '90s', '00:05:00', '25' (=minuti) -> secondi."""
    s = in_cifre(re.sub(r"\s+", " ", senza_accenti(testo).replace("'", " ")).strip())
    for schema, al_posto in _DURATE_PARLATE:
        s = re.sub(schema, al_posto, s)
    if re.fullmatch(r"\d+(?:[.,]\d+)?", s):
        return int(float(s.replace(",", ".")) * 60)
    m = re.fullmatch(r"(\d+):(\d{1,2})(?::(\d{1,2}))?", s)
    if m:
        if m.group(3) is not None:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        return int(m.group(1)) * 60 + int(m.group(2))
    totale = 0.0
    for num, unita in _RE_DURATA.findall(s):
        totale += float(num.replace(",", ".")) * _UNITA[unita.lower()]
    resto = _RE_DURATA.sub("", s)
    resto = re.sub(r"\b(e|and|per|di|tra|fra)\b|[,+]", "", resto).strip()
    if totale <= 0 or resto:
        raise UserError(f"Durata non valida: '{testo}'. Esempi: '10m', '1h30m', '45 secondi', '2 ore'.")
    return int(round(totale))
