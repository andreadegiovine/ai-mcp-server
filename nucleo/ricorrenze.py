"""Ripetizioni degli eventi del calendario: dal linguaggio comune alle regole RRULE (RFC 5545) e viceversa."""

import re
from datetime import UTC, datetime, time, timedelta

from nucleo.configurazione import TZ
from nucleo.server import UserError
from nucleo.utilita import GIORNI, in_cifre, parse_data_ora, senza_accenti

_SIGLE = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
_RE_GIORNO = re.compile(
    r"\b(lun(?:edi)?|mar(?:tedi)?|mer(?:coledi)?|gio(?:vedi)?|ven(?:erdi)?|sab(?:ato)?|dom(?:enica|eniche)?)\b"
)
_PREFISSI = ("lun", "mar", "mer", "gio", "ven", "sab", "dom")
_ORDINALI = {"primo": 1, "prima": 1, "secondo": 2, "seconda": 2, "terzo": 3, "terza": 3, "quarto": 4, "quarta": 4}
_ORDINALI |= {"ultimo": -1, "ultima": -1}
_UNITA = (("giorn", "DAILY"), ("settiman", "WEEKLY"), ("mes", "MONTHLY"), ("mensil", "MONTHLY"), ("ann", "YEARLY"))
_ESEMPI = "'ogni giorno', 'ogni lunedì e giovedì', 'ogni 2 settimane', 'ogni mese', 'ogni anno', 'giorni feriali'"
NESSUNA = {"no", "mai", "nessuna", "non si ripete"}


def _indice(giorno: str) -> int:
    return _PREFISSI.index(giorno[:3])


def _tra(inizio: datetime, numero: int, unita: str) -> datetime:
    if unita.startswith("giorn"):
        return inizio + timedelta(days=numero)
    if unita.startswith("settiman"):
        return inizio + timedelta(weeks=numero)
    mesi = inizio.month - 1 + numero * (12 if unita.startswith("ann") else 1)
    return inizio.replace(year=inizio.year + mesi // 12, month=mesi % 12 + 1, day=min(inizio.day, 28))


def _limite(testo: str, inizio: datetime, tutto_il_giorno: bool) -> tuple[str, str]:
    """(testo senza il limite, ';UNTIL=...' o ';COUNT=...')."""
    if m := re.search(r"\bper (\d{1,3}) (?:volte|ripetizioni|occorrenze)\b", testo):
        return testo.replace(m.group(0), " "), f";COUNT={int(m.group(1))}"
    if m := re.search(r"\bper (\d{1,3}) (giorn[oi]|settiman[ae]|mes[ei]|ann[oi])\b", testo):
        ultimo = _tra(inizio, int(m.group(1)), m.group(2)) - timedelta(days=1)
    elif m := re.search(r"\b(?:fino (?:a|al|all|alla|ad)|entro(?: il)?)\b(.+)$", testo):
        ultimo = parse_data_ora(m.group(1).strip(), futuro=True)[0]
        if ultimo.date() < inizio.date():
            raise UserError("La data in cui la ripetizione finisce viene prima dell'inizio dell'evento.")
    else:
        return testo, ""
    if tutto_il_giorno:
        fine = f"{ultimo:%Y%m%d}"
    else:
        fine = f"{datetime.combine(ultimo.date(), time(23, 59, 59), TZ).astimezone(UTC):%Y%m%dT%H%M%SZ}"
    return testo.replace(m.group(0), " "), f";UNTIL={fine}"


def interpreta(testo: str, inizio: datetime, tutto_il_giorno: bool) -> tuple[str, datetime]:
    """Regola RRULE e data della prima occorrenza (il primo giorno previsto dalla regola, da 'inizio' in poi)."""
    if re.match(r"(?i)(rrule:)?freq=", testo.strip()):
        return "RRULE:" + re.sub(r"(?i)^rrule:", "", testo.strip()).upper(), inizio
    t = in_cifre(re.sub(r"\s+", " ", senza_accenti(testo).replace("'", " ")).strip())
    t, limite = _limite(t, inizio, tutto_il_giorno)

    if m := re.search(rf"\b({'|'.join(_ORDINALI)}|1|2|3|4) {_RE_GIORNO.pattern[2:]}(?=.*\bmese\b|.*\bmensil|$)", t):
        if "mes" in t or "mensil" in t:
            n = _ORDINALI.get(m.group(1)) or int(m.group(1))
            g = _indice(m.group(2))
            for i in range(70):
                giorno = inizio + timedelta(days=i)
                ultimo = (giorno + timedelta(days=7)).month != giorno.month
                if giorno.weekday() == g and (ultimo if n < 0 else (giorno.day - 1) // 7 + 1 == n):
                    return f"RRULE:FREQ=MONTHLY;BYDAY={n}{_SIGLE[g]}{limite}", giorno

    if re.search(r"\b(ferial[ei]|lavorativ[oi])\b|\blun(?:edi)? (?:al|a) ven(?:erdi)?\b", t):
        giorni = {0, 1, 2, 3, 4}
    elif re.search(r"\b(weekend|week end|fine settimana)\b", t):
        giorni = {5, 6}
    else:
        giorni = {_indice(g) for g in _RE_GIORNO.findall(t)}
    intervallo = 2 if re.search(r"\b(altr[oai]|altern[eoai])\b|\bsi e una? no\b", t) else 1
    if m := re.search(r"\bogni (\d{1,2}) (?:giorni|settimane|mesi|anni)\b", t):
        intervallo = max(1, int(m.group(1)))
    frequenza = "WEEKLY" if giorni else next((f for radice, f in _UNITA if re.search(rf"\b{radice}", t)), "")
    if not frequenza and re.search(r"\bquotidian", t):
        frequenza = "DAILY"
    if not frequenza:
        raise UserError(f"Non capisco la ripetizione '{testo}'. Esempi: {_ESEMPI}, anche con 'fino al 30/6/2027'.")
    regola = f"RRULE:FREQ={frequenza}" + (f";INTERVAL={intervallo}" if intervallo > 1 else "")
    if giorni:
        regola += ";BYDAY=" + ",".join(_SIGLE[g] for g in sorted(giorni))
        while inizio.weekday() not in giorni:  # altrimenti Google aggiunge un evento in un giorno non chiesto
            inizio += timedelta(days=1)
    return regola + limite, inizio


def descrivi(regole: list[str]) -> str:
    """'ogni 2 settimane di lunedì, fino al 30/06/2027': la regola in italiano, per l'elenco e le conferme."""
    regola = next((r for r in regole if r.upper().startswith("RRULE:")), "")
    campi = dict(c.split("=", 1) for c in regola[6:].split(";") if "=" in c)
    n = int(campi.get("INTERVAL") or 1)
    nomi = {"DAILY": ("giorno", "giorni"), "WEEKLY": ("settimana", "settimane"), "MONTHLY": ("mese", "mesi")}
    uno, molti = nomi.get(campi.get("FREQ", ""), ("anno", "anni"))
    testo = f"ogni {n} {molti}" if n > 1 else f"ogni {uno}"
    if campi.get("BYDAY"):
        giorni = []
        for voce in campi["BYDAY"].split(","):
            numero, sigla = voce[:-2], voce[-2:]
            if sigla in _SIGLE:
                ordinale = {"": "", "-1": "ultimo "}.get(numero, f"{numero}° ")
                giorni.append(ordinale + GIORNI[_SIGLE.index(sigla)])
        testo += f" ({', '.join(giorni)})"
    if campi.get("COUNT"):
        testo += f", {campi['COUNT']} volte"
    if campi.get("UNTIL"):
        fine = campi["UNTIL"]
        testo += f", fino al {fine[6:8]}/{fine[4:6]}/{fine[:4]}"
    return testo
