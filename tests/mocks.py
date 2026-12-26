"""Server finti per i test: Home Assistant + sito web + API esterne (meteo, news, cambi)."""

import asyncio
import io
import json
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket

TOKEN = "test-token"
ROMA = ZoneInfo("Europe/Rome")
CALLS = []


def _st(eid, state, **attrs):
    return {
        "entity_id": eid,
        "state": state,
        "attributes": attrs,
        "last_changed": datetime.now(UTC).isoformat(),
        "last_updated": datetime.now(UTC).isoformat(),
    }


STATES = {
    s["entity_id"]: s
    for s in [
        _st(
            "sensor.temperatura_soggiorno",
            "21.4",
            friendly_name="Temperatura Soggiorno",
            unit_of_measurement="°C",
            device_class="temperature",
        ),
        _st("sensor.mokka_autonomia", "187", friendly_name="Mokka-e Autonomia", unit_of_measurement="km"),
        _st(
            "sensor.consumo_istantaneo",
            "1340",
            friendly_name="Consumo istantaneo casa",
            unit_of_measurement="W",
            device_class="power",
        ),
        _st("light.cucina", "off", friendly_name="Luce Cucina", supported_color_modes=["brightness"]),
        _st("light.soggiorno", "on", friendly_name="Lampada Soggiorno", brightness=128),
        _st("lock.porta_ingresso", "locked", friendly_name="Serratura Ingresso"),
        _st("cover.garage", "closed", friendly_name="Basculante Garage", device_class="garage"),
        _st("cover.tapparella_camera", "open", friendly_name="Tapparella Camera", current_position=100),
        _st(
            "camera.giardino",
            "idle",
            friendly_name="Telecamera giardino",
            access_token="SEGRETISSIMO",
            entity_picture="/api/camera_proxy/x?token=SEGRETISSIMO",
        ),
        _st("switch.caldaia", "on", friendly_name="Caldaia"),
        _st("script.apri_cancello", "off", friendly_name="Apri cancello"),
        _st("script.buonanotte", "off", friendly_name="Buonanotte"),
        _st(
            "sensor.energia_casa",
            "15230.4",
            friendly_name="Energia Casa",
            unit_of_measurement="kWh",
            device_class="energy",
            state_class="total_increasing",
        ),
        _st("media_player.cucina", "idle", friendly_name="Speaker Cucina", volume_level=0.4),
        _st("weather.casa", "sunny", friendly_name="Meteo casa", temperature=18),
        _st("todo.lista_della_spesa", "2", friendly_name="Lista della spesa"),
    ]
}
AREAS = {
    "sensor.temperatura_soggiorno": "Soggiorno",
    "light.soggiorno": "Soggiorno",
    "light.cucina": "Cucina",
    "media_player.cucina": "Cucina",
    "cover.tapparella_camera": "Camera",
}
SERVICES = [
    {
        "domain": "light",
        "services": {"turn_on": {"fields": {"brightness_pct": {"example": 50}}}, "turn_off": {}, "toggle": {}},
    },
    {"domain": "lock", "services": {"lock": {}, "unlock": {}}},
    {"domain": "cover", "services": {"open_cover": {}, "close_cover": {}, "set_cover_position": {}}},
    {"domain": "switch", "services": {"turn_on": {}, "turn_off": {}}},
    {
        "domain": "homeassistant",
        "services": {"restart": {}, "stop": {}, "turn_on": {}, "turn_off": {}, "reload_all": {}},
    },
    {"domain": "camera", "services": {"snapshot": {}}},
    {"domain": "scene", "services": {"turn_on": {}, "apply": {}, "create": {}}},
    {"domain": "script", "services": {"turn_on": {}, "apri_cancello": {}, "buonanotte": {}}},
    {"domain": "weather", "services": {"get_forecasts": {"response": {"optional": False}}}},
    {
        "domain": "media_player",
        "services": {"play_media": {}, "media_pause": {}, "media_play": {}, "media_stop": {}, "volume_set": {}},
    },
    {"domain": "persistent_notification", "services": {"create": {}}},
    {"domain": "notify", "services": {"mobile_app_test": {}}},
    {"domain": "shell_command", "services": {"rm_rf": {}}},
    {
        "domain": "todo",
        "services": {
            "get_items": {"response": {"optional": False}},
            "add_item": {},
            "update_item": {},
            "remove_item": {},
        },
    },
]
# voci della lista della spesa (servizi todo.*)
TODO = [
    {"uid": "u1", "summary": "Latte", "status": "needs_action"},
    {"uid": "u2", "summary": "Pane integrale", "status": "needs_action"},
]
MEDIA = {"fine": 0}


def _auth(req):
    return req.headers.get("authorization") == f"Bearer {TOKEN}"


def _media_tick():
    mp = STATES["media_player.cucina"]
    if mp["state"] == "playing" and MEDIA["fine"] and time.time() > MEDIA["fine"]:
        mp["state"] = "idle"


async def radice_hass(req):
    return JSONResponse({"message": "API running."}) if _auth(req) else Response(status_code=401)


async def states(req):
    if not _auth(req):
        return PlainTextResponse("401: Unauthorized", 401)
    _media_tick()
    return JSONResponse(list(STATES.values()))


async def state(req):
    if not _auth(req):
        return PlainTextResponse("401", 401)
    _media_tick()
    eid = req.path_params["eid"]
    if eid not in STATES:
        return JSONResponse({"message": "Entity not found."}, 404)
    return JSONResponse(STATES[eid])


async def template(req):
    if not _auth(req):
        return PlainTextResponse("401", 401)
    ids = list(STATES)
    return PlainTextResponse(json.dumps({"e": ids, "a": [AREAS.get(i) for i in ids]}))


async def services(req):
    if not _auth(req):
        return PlainTextResponse("401", 401)
    return JSONResponse(SERVICES)


async def call(req):
    if not _auth(req):
        return PlainTextResponse("401", 401)
    d, s = req.path_params["d"], req.path_params["s"]
    data = await req.json()
    CALLS.append((d, s, data))
    ids = data.get("entity_id", [])
    ids = [ids] if isinstance(ids, str) else ids
    changed = []
    for i in ids:
        st = STATES.get(i)
        if not st:
            continue
        if s == "turn_on":
            st["state"] = "on"
            if "brightness_pct" in data:
                st["attributes"]["brightness"] = round(data["brightness_pct"] * 2.55)
        elif s == "turn_off":
            st["state"] = "off"
        elif s == "unlock":
            st["state"] = "unlocked"
        elif s == "open_cover":
            st["state"] = "open"
        elif s == "play_media":
            st["state"] = "playing"
            st["attributes"]["media_content_id"] = data["media_content_id"]
            MEDIA["fine"] = time.time() + 5  # ogni "brano" dura 5 secondi
        elif s == "media_pause":
            st["state"] = "paused"
        elif s == "media_play":
            st["state"] = "playing"
        elif s == "media_stop":
            st["state"] = "idle"
            MEDIA["fine"] = 0
        elif s == "volume_set":
            st["attributes"]["volume_level"] = data["volume_level"]
        changed.append(st)
    if d == "todo":
        if s == "add_item":
            TODO.append({"uid": f"u{len(TODO) + 1}", "summary": data["item"], "status": "needs_action"})
        elif s == "update_item":
            for v in TODO:
                if data["item"] in (v["uid"], v["summary"]):
                    v["status"] = data.get("status", v["status"])
        elif s == "remove_item":
            TODO[:] = [v for v in TODO if data["item"] not in (v["uid"], v["summary"])]
        elif s == "get_items":
            voci = [v for v in TODO if not data.get("status") or v["status"] in data["status"]]
            return JSONResponse({"changed_states": [], "service_response": {data["entity_id"]: {"items": voci}}})
        STATES["todo.lista_della_spesa"]["state"] = str(sum(v["status"] == "needs_action" for v in TODO))
        return JSONResponse([])
    if "return_response" in req.query_params:
        return JSONResponse(
            {"changed_states": changed, "service_response": {"weather.casa": {"forecast": [{"t": 20}]}}}
        )
    if s == "get_forecasts":
        return PlainTextResponse("400: Service call requires responses but caller did not ask for responses", 400)
    return JSONResponse(changed)


async def camera_proxy(req):
    if not _auth(req):
        return PlainTextResponse("401", 401)
    if req.path_params["eid"] not in STATES:
        return PlainTextResponse("404", 404)
    return Response(_png((20, 120, 40)), media_type="image/png")


HISTORY_RICHIESTE = []  # query string delle richieste allo storico dettagliato
STATS_RICHIESTE = []  # richieste WebSocket delle statistiche a lungo termine


async def history(req):
    if not _auth(req):
        return PlainTextResponse("401", 401)
    q = req.query_params
    HISTORY_RICHIESTE.append(dict(q))
    eid = q["filter_entity_id"]
    inizio = datetime.fromisoformat(req.path_params["ts"])
    fine = datetime.fromisoformat(q["end_time"]) if "end_time" in q else datetime.now(UTC)
    base = datetime.now(UTC) - timedelta(hours=5)  # il recorder finto ha solo le ultime 5 ore
    pts = [
        {
            "entity_id": eid,
            "state": str(20 + i * 0.5),
            "last_changed": (base + timedelta(minutes=30 * i)).isoformat(),
            "attributes": {"unit_of_measurement": "°C"},
        }
        for i in range(10)
        if inizio <= base + timedelta(minutes=30 * i) <= fine
    ]
    # Come Home Assistant: no_attributes toglie gli attributi; minimal_response li lascia solo al primo punto
    for i, pt in enumerate(pts):
        if "no_attributes" in q or ("minimal_response" in q and i > 0):
            pt.pop("attributes")
    return JSONResponse([pts] if pts else [])


def _statistiche(eid, inizio, fine, periodo):
    """Statistiche finte: energia (contatore, 'change') e temperatura (misura, mean/min/max)."""
    passo = {"hour": timedelta(hours=1), "day": timedelta(days=1)}.get(periodo)
    righe, t = [], inizio
    while t < fine:
        if periodo == "month":  # come Home Assistant: mesi nel fuso orario locale
            loc = t.astimezone(ROMA)
            succ = (loc.replace(day=1) + timedelta(days=32)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        else:
            succ = t + passo
        g = t.day
        if eid == "sensor.energia_casa":
            righe.append({"start": t.timestamp() * 1000, "end": succ.timestamp() * 1000, "change": 10.0 + g % 3})
        elif eid == "sensor.temperatura_soggiorno":
            righe.append(
                {
                    "start": t.timestamp() * 1000,
                    "end": succ.timestamp() * 1000,
                    "mean": 20.0 + g % 5,
                    "min": 18.0 + g % 5,
                    "max": 23.0 + g % 5,
                }
            )
        t = succ
    return righe


async def hass_websocket(ws: WebSocket):
    await ws.accept()
    await ws.send_json({"type": "auth_required", "ha_version": "2026.12.0"})
    auth = await ws.receive_json()
    if auth.get("access_token") != TOKEN:
        await ws.send_json({"type": "auth_invalid", "message": "Invalid access token"})
        await ws.close()
        return
    await ws.send_json({"type": "auth_ok", "ha_version": "2026.12.0"})
    while True:
        try:
            msg = await ws.receive_json()
        except Exception:
            return
        STATS_RICHIESTE.append(msg)
        if msg.get("type") != "recorder/statistics_during_period":
            await ws.send_json(
                {
                    "id": msg.get("id"),
                    "type": "result",
                    "success": False,
                    "error": {"code": "unknown_command", "message": "Unknown command."},
                }
            )
            continue
        inizio = datetime.fromisoformat(msg["start_time"])
        fine = datetime.fromisoformat(msg["end_time"])
        risultato = {}
        for eid in msg["statistic_ids"]:
            righe = _statistiche(eid, inizio, fine, msg["period"])
            if righe:
                risultato[eid] = righe
        await ws.send_json({"id": msg["id"], "type": "result", "success": True, "result": risultato})


hass_app = Starlette(
    routes=[
        Route("/api/", radice_hass),
        Route("/api/states", states),
        Route("/api/states/{eid}", state),
        Route("/api/template", template, methods=["POST"]),
        Route("/api/services", services),
        Route("/api/services/{d}/{s}", call, methods=["POST"]),
        Route("/api/history/period/{ts:path}", history),
        Route("/api/camera_proxy/{eid}", camera_proxy),
        WebSocketRoute("/api/websocket", hass_websocket),
    ]
)

# --------------------------------------------------------------------------- web


def _png(colore=(200, 30, 30)):
    from PIL import Image

    b = io.BytesIO()
    Image.new("RGB", (640, 480), colore).save(b, "PNG")
    return b.getvalue()


def _pdf():
    # PDF minimale con testo
    testo = "Relazione tecnica: il fotovoltaico produce 4200 kWh annui."
    stream = f"BT /F1 12 Tf 50 750 Td ({testo}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offs = []
    for i, o in enumerate(objs, 1):
        offs.append(out.tell())
        out.write(b"%d 0 obj\n" % i + o + b"\nendobj\n")
    x = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1))
    for o in offs:
        out.write(b"%010d 00000 n \n" % o)
    out.write(b"trailer << /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, x))
    return out.getvalue()


ARTICOLO = (
    """<html><head><title>Guida alla pasta perfetta</title>
<meta property="og:image" content="http://127.0.0.1:18080/img/pasta.png"></head><body>
<nav>Menu Home Contatti</nav><article><h1>Guida alla pasta perfetta</h1>
"""
    + "".join(
        f"<p>Paragrafo {i}: "
        + " ".join(f"frase {i}-{j} sulla cottura della pasta numero {i * j + 7} con acqua salata." for j in range(8))
        + "</p>"
        for i in range(60)
    )
    + """
<img src="/img/pasta.png" width="640" height="480"></article><footer>Copyright</footer></body></html>"""
)


async def articolo(req):
    return HTMLResponse(ARTICOLO)


async def img(req):
    return Response(_png(), media_type="image/png")


async def pdf(req):
    return Response(_pdf(), media_type="application/pdf")


async def big(req):
    return Response(b"x" * 1000, media_type="application/octet-stream")


async def lento(req):
    """File da 3 MB inviato in 3 secondi, con la dimensione dichiarata: per l'avanzamento dei download."""
    import asyncio

    async def blocchi():
        for _ in range(12):
            await asyncio.sleep(0.25)
            yield b"x" * 256 * 1024

    return StreamingResponse(
        blocchi(), media_type="application/octet-stream", headers={"content-length": str(12 * 256 * 1024)}
    )


async def redirect_locale(req):
    return Response(status_code=302, headers={"location": "http://169.254.169.254/latest/meta-data"})


_OMONIMI = {
    "barcellona": [("Barcellona Pozzo di Gotto", "IT", 41000), ("Barcellona", "ES", 1620000)],
    "parigi": [("Parigi", "IT", None), ("Parigi", "FR", 2138000)],
    "alessandria": [("Alessandria", "IT", 93000), ("Alessandria", "EG", 5200000)],
    "nicosia": [("Nicosia", "IT", 13000), ("Nicosia", "CY", 200452)],
}


async def geo(req):
    if omonimi := _OMONIMI.get(req.query_params.get("name", "").lower()):
        return JSONResponse(
            {
                "results": [
                    {"name": n, "country_code": c, "country": c, "population": p, "latitude": 1.0, "longitude": 2.0}
                    for n, c, p in omonimi
                ]
            }
        )
    return JSONResponse(
        {
            "results": [
                {
                    "name": "Priolo Gargallo",
                    "latitude": 37.16,
                    "longitude": 15.18,
                    "country": "Italia",
                    "country_code": "IT",
                    "admin1": "Sicilia",
                    "admin2": "Siracusa",
                }
            ]
        }
    )


async def forecast(req):
    now = datetime.now()
    hours = [
        (now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=h - 2)).strftime("%Y-%m-%dT%H:00")
        for h in range(48)
    ]
    days = [
        (now + timedelta(days=d)).strftime("%Y-%m-%d") for d in range(int(req.query_params.get("forecast_days", 3)))
    ]
    return JSONResponse(
        {
            "current": {
                "time": now.strftime("%Y-%m-%dT%H:%M"),
                "temperature_2m": 19.2,
                "apparent_temperature": 18.5,
                "relative_humidity_2m": 70,
                "precipitation": 0,
                "weather_code": 2,
                "cloud_cover": 40,
                "wind_speed_10m": 12,
                "wind_direction_10m": 200,
                "wind_gusts_10m": 25,
                "is_day": 1,
                "pressure_msl": 1015,
            },
            "hourly": {
                "time": hours,
                "temperature_2m": [18] * 48,
                "precipitation_probability": [10] * 48,
                "precipitation": [0] * 48,
                "weather_code": [1] * 48,
            },
            "daily": {
                "time": days,
                "weather_code": [61] * len(days),
                "temperature_2m_max": [22] * len(days),
                "temperature_2m_min": [14] * len(days),
                "precipitation_sum": [3.2] * len(days),
                "precipitation_probability_max": [80] * len(days),
                "wind_speed_10m_max": [30] * len(days),
                "sunrise": [d + "T06:50" for d in days],
                "sunset": [d + "T16:55" for d in days],
                "uv_index_max": [3] * len(days),
            },
        }
    )


async def news(req):
    rss = """<?xml version="1.0"?><rss><channel>
<item><title>Notizia uno - Fonte A</title><link>https://example.com/1</link><pubDate>Tue, 17 Nov 2026 10:00:00 GMT</pubDate><source>Fonte A</source></item>
<item><title>Notizia due - Fonte B</title><link>https://example.com/2</link><pubDate>Tue, 17 Nov 2026 09:00:00 GMT</pubDate><source>Fonte B</source></item>
</channel></rss>"""
    return Response(rss, media_type="application/rss+xml")


async def fx(req):
    if req.query_params.get("base") == "XXX":
        return JSONResponse({"message": "not found"}, 404)
    return JSONResponse({"date": "2026-11-17", "rates": {req.query_params["symbols"]: 1.0832}})


WA = []  # richieste ricevute dal gateway WhatsApp finto


async def openwa(req):
    if req.headers.get("x-api-key") != "owa-key":
        return JSONResponse({"error": "unauthorized"}, 401)
    if req.path_params["sid"] != "3f6c1a2e-sessione":
        return JSONResponse({"error": "session not found"}, 404)
    WA.append((req.url.path, await req.json()))
    return JSONResponse({"messageId": f"msg{len(WA)}", "timestamp": 1}, 201)


GITHUB_PR = []  # pull request ricevute dalle API GitHub finte


async def gh_repo(req):
    if req.headers.get("authorization") != "Bearer gh-test-token":
        return JSONResponse({"message": "Bad credentials"}, 401)
    return JSONResponse({"full_name": f"{req.path_params['o']}/{req.path_params['r']}", "default_branch": "main"})


async def gh_pulls(req):
    if req.headers.get("authorization") != "Bearer gh-test-token":
        return JSONResponse({"message": "Bad credentials"}, 401)
    corpo = await req.json()
    GITHUB_PR.append((req.path_params["o"], req.path_params["r"], corpo))
    return JSONResponse(
        {"number": 7, "html_url": f"https://github.com/{req.path_params['o']}/{req.path_params['r']}/pull/7"}, 201
    )


DIST_DIR = None  # cartella con le distribuzioni finte di Node.js, Go e uv (impostata dai test)


async def dist(req):
    p = DIST_DIR / req.path_params["p"] if DIST_DIR else None
    if not p or not p.is_file():
        return Response(status_code=404)
    return Response(p.read_bytes())


# --- Sito per la navigazione interattiva (naviga_*) ---
NAV_RICEVUTI = []  # dati arrivati al sito con richieste diverse da GET
_NAV = {
    "/nav/": """<!doctype html><html><head><title>Home</title></head><body><h1>Benvenuto</h1>
<a href="/nav/pagina2">Vai a pagina 2</a>
<form action="/nav/cerca"><input name="q" placeholder="cerca qui"><button type="submit">Cerca</button></form>
</body></html>""",
    "/nav/pagina2": """<!doctype html><html><head><title>Pagina 2</title></head><body><h1>Sezione due</h1>
<a href="/nav/">Torna a home</a></body></html>""",
    "/nav/login": """<!doctype html><html><head><title>Accesso</title></head><body>
<form method="post" action="/nav/accedi">
<label>Nome dell'utente <input name="utente"></label>
<input type="password" name="pw" placeholder="password"><input type="hidden" name="csrf" value="xyz">
<button type="submit">Accedi</button></form></body></html>""",
    "/nav/schede": """<!doctype html><html><head><title>Schede</title></head><body><h1>Partenza</h1>
<a href="/nav/pagina2" target="_blank">Nuova scheda</a> <a href="/nav/lenta" target="_blank">Scheda lenta</a>
<button onclick="window.open('/nav/pagina2')">Finestra</button>
<form method="post" action="/nav/accedi" target="_blank"><input name="nome" placeholder="nome">
<button type="submit">Spedisci</button></form></body></html>""",
    "/nav/app": """<!doctype html><html><head><title>App</title></head><body>
<input id="msg" placeholder="messaggio"><button id="manda">Manda</button><p id="esito">pronto</p>
<script>
fetch('/nav/telemetria', {method: 'POST', body: JSON.stringify({evento: 'apertura'})});
document.getElementById('manda').onclick = async () => {
  try {
    const r = await fetch('/nav/api', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({testo: document.getElementById('msg').value})});
    document.getElementById('esito').innerText = 'inviato ' + r.status;
  } catch (e) { document.getElementById('esito').innerText = 'errore di invio'; }
};
</script></body></html>""",
}


async def nav_pagina(req):
    pagina = _NAV.get(req.url.path)
    if pagina is None:
        return HTMLResponse("<html><body>Non trovato</body></html>", status_code=404)
    return HTMLResponse(pagina)


async def nav_lenta(req):
    await asyncio.sleep(1.5)
    return HTMLResponse("<html><head><title>Lenta</title></head><body>Arrivata tardi</body></html>")


async def nav_cerca(req):
    return HTMLResponse(
        f"<html><head><title>Risultati</title></head><body>Risultati per: {req.query_params.get('q', '')}</body></html>"
    )


async def nav_ricevi(req):
    corpo = (await req.body()).decode()
    NAV_RICEVUTI.append((req.url.path, corpo))
    if req.url.path == "/nav/accedi":
        return HTMLResponse("<html><head><title>Area riservata</title></head><body>Accesso eseguito</body></html>")
    return JSONResponse({"ok": True})


async def nav_cookie(req):
    r = HTMLResponse("<html><head><title>cookie</title></head><body>impostato</body></html>")
    r.set_cookie("sessione", "UTENTE-A")
    return r


async def nav_chi(req):
    return HTMLResponse(
        f"<html><head><title>chi</title></head><body>cookie: {req.cookies.get('sessione', 'nessuno')}</body></html>"
    )


async def stazioni_radio(req):
    nome = req.query_params.get("name", "").lower()
    if nome == "logo privato":
        stazione = {"name": "Logo privato", "url_resolved": "http://127.0.0.1:18080/flusso-logo"}
        return JSONResponse([{**stazione, "favicon": "http://192.168.1.1/logo.png"}])
    tutte = [
        {"name": "Radio Prova", "url_resolved": "http://192.168.1.50/flusso", "countrycode": "IT", "country": "Italy"},
        {
            "name": "Radio Prova",
            "url_resolved": "http://127.0.0.1:18080/flusso-doppione",
            "countrycode": "IT",
            "country": "Italy",
        },
        {
            "name": "Radio Prova Jazz",
            "url_resolved": "http://127.0.0.1:18080/flusso-jazz",
            "favicon": "http://127.0.0.1:18080/logo.png",
            "countrycode": "US",
            "country": "USA",
            "tags": "jazz",
        },
    ]
    return JSONResponse([s for s in tutte if nome in s["name"].lower()])


# --- Sorgente audio finta (come i server di YouTube) ------------------------------------
# nome -> dati, velocita (byte/s), cade (posizioni a cui chiude la connessione, una volta ciascuna), muore (da lì in
# poi risponde 403), ferma (posizioni a cui smette di mandare senza chiudere, una volta), scade (da lì in poi 403 se
# l'indirizzo non ha ?nuovo), occupata (403 alla seconda richiesta insieme), range (False = ignora Range), lunghezza (False = non la dice), stato, tipo
class CadutaVoluta(Exception):
    pass


class FlussoFragile(StreamingResponse):
    """Chiude la connessione a metà, se la sorgente cade."""

    async def stream_response(self, send):
        try:
            await super().stream_response(send)
        except CadutaVoluta:
            pass


CDN = {}
CDN_LOG = []  # (nome, inizio, fine) di ogni richiesta


async def cdn(req):
    import re

    nome = req.path_params["nome"]
    c = CDN[nome]
    dati = c["dati"]
    m = re.fullmatch(r"bytes=(\d+)-(\d*)", req.headers.get("range", "")) if c.get("range", True) else None
    da, a = (int(m[1]), min(int(m[2] or len(dati) - 1), len(dati) - 1)) if m else (0, len(dati) - 1)
    CDN_LOG.append((nome, da, a))
    scaduto = da >= c.get("scade", len(dati) + 1) and "nuovo" not in req.query_params
    occupata = c.get("occupata") and c.get("aperte", 0)
    if c.get("stato") or da >= c.get("muore", len(dati) + 1) or scaduto or occupata:
        return PlainTextResponse("no", status_code=c.get("stato", 403))

    async def corpo():
        c["aperte"] = c.get("aperte", 0) + 1
        try:
            async for pezzo in pezzi():
                yield pezzo
        finally:
            c["aperte"] -= 1

    async def pezzi():
        pos = da
        while pos <= a:
            fino = min(pos + 8192, a + 1, c.get("muore", a + 1))
            if pos in c.get("ferma", []):
                c["ferma"].remove(pos)
                await asyncio.sleep(60)
            for x in sorted(c.get("cade", []) + c.get("ferma", [])):
                if pos < x < fino:
                    fino = x
            yield dati[pos:fino]
            pos = fino
            if pos in c.get("cade", []) or (pos <= a and pos >= c.get("muore", a + 1)):
                if pos in c.get("cade", []):
                    c["cade"].remove(pos)
                raise CadutaVoluta
            if c.get("velocita"):
                await asyncio.sleep(8192 / c["velocita"])

    testate = {"Content-Range": f"bytes {da}-{a}/{len(dati)}"} if m else {}
    if c.get("lunghezza", True):
        testate["Content-Length"] = str(a - da + 1)
    return FlussoFragile(corpo(), status_code=206 if m else 200, headers=testate, media_type=c.get("tipo", "audio/mp4"))


async def goccia(req):
    """Manda un byte ogni 0,2 secondi: ogni attesa è breve, il totale no."""

    async def corpo():
        for _ in range(50):
            yield b"x"
            await asyncio.sleep(0.2)

    return StreamingResponse(corpo(), media_type="application/octet-stream")


web_app = Starlette(
    routes=[
        Route("/cdn/{nome}", cdn),
        Route("/json/stations/search", stazioni_radio),
        Route("/nav/cerca", nav_cerca),
        Route("/nav/lenta", nav_lenta),
        Route("/nav/cookie", nav_cookie),
        Route("/nav/chi", nav_chi),
        Route("/nav/accedi", nav_ricevi, methods=["POST"]),
        Route("/nav/api", nav_ricevi, methods=["POST"]),
        Route("/nav/telemetria", nav_ricevi, methods=["POST"]),
        Route("/nav/{p:path}", nav_pagina),
        Route("/articolo", articolo),
        Route("/img/pasta.png", img),
        Route("/doc.pdf", pdf),
        Route("/file.bin", big),
        Route("/lento.bin", lento),
        Route("/goccia.bin", goccia),
        Route("/redirect-locale", redirect_locale),
        Route("/geo", geo),
        Route("/forecast", forecast),
        Route("/rss", news),
        Route("/fx/latest", fx),
        Route("/dist/{p:path}", dist),
        Route("/repos/{o}/{r}", gh_repo),
        Route("/repos/{o}/{r}/pulls", gh_pulls, methods=["POST"]),
        Route("/api/sessions/{sid}/messages/send-text", openwa, methods=["POST"]),
        Route("/api/sessions/{sid}/messages/send-image", openwa, methods=["POST"]),
    ]
)


# --- Bridge Echo finto (ai-echo-dot-bridge): API REST + strumento MCP set_volume ---------
BRIDGE = {
    "legge": False,  # legge davvero l'audio degli URL ricevuti
    "letti": {},  # url -> byte letti
    "calls": [],
    "timers": [],
    "alarms": [],
    "announces": [],
    "notifies": [],
    "music": {"state": "idle", "url": "", "title": "", "start": 0.0, "headers": {}},
    "volume": 0.4,
    "volume_camera": 0.3,
    "ultimo": "Echo Cucina",  # Echo dell'ultima richiesta vocale
    "un_solo_echo": False,  # True = il bridge ha solo l'Echo della cucina
    "api_volume": True,  # False = bridge precedente a /api/volume
    "sleep": None,
    "guasti": set(),  # URL audio che il bridge non riesce ad aprire
    "dnd": False,
    "muto": "",  # motivo per cui annunci e notifiche non riescono
}
BRIDGE_TOKEN = "bridge-token"
ECHO_NOME = "Echo Cucina"


async def _leggi_audio(url):
    import httpx

    async with httpx.AsyncClient(trust_env=False) as http:
        BRIDGE["letti"][url] = (await http.get(url)).content


def _bridge_mcp():
    from mcp.server.fastmcp import FastMCP

    m = FastMCP("echo-bridge-finto", streamable_http_path="/mcp", stateless_http=True, json_response=True)

    @m.tool()
    async def set_volume(level: int, echo: str = "") -> dict:
        BRIDGE["calls"].append(("set_volume", {"level": level, "echo": echo}))
        nome = echo or BRIDGE["ultimo"]
        BRIDGE["volume" if nome == ECHO_NOME else "volume_camera"] = level / 100
        return {"echo": nome, "volume": level}

    async def leggi(req):
        if req.headers.get("authorization") != f"Bearer {BRIDGE_TOKEN}":
            return None
        if req.method == "GET":
            return dict(req.query_params)
        return await req.json()

    def risposta(corpo):
        return JSONResponse({"echo": ECHO_NOME, **corpo})

    def errore(msg, codice=400):
        return JSONResponse({"error": msg}, status_code=codice)

    @m.custom_route("/api/echos", methods=["GET"])
    async def echos(req):
        if await leggi(req) is None:
            return errore("unauthorized", 401)
        cucina = {"name": ECHO_NOME, "node": "echo-cucina", "address": "192.168.1.50", "connected": True}
        camera = {"name": "Echo Camera", "node": "echo-camera", "address": "192.168.1.51", "connected": True}
        elenco = [cucina | {"volume": BRIDGE["volume"]}, camera | {"volume": BRIDGE["volume_camera"]}]
        return JSONResponse(elenco[:1] if BRIDGE["un_solo_echo"] else elenco)

    @m.custom_route("/api/volume", methods=["GET"])
    async def volume(req):
        b = await leggi(req)
        if b is None:
            return errore("unauthorized", 401)
        if not BRIDGE["api_volume"]:
            return Response("Not Found", status_code=404)
        nome = b.get("echo") or BRIDGE["ultimo"]
        v = BRIDGE["volume" if nome == ECHO_NOME else "volume_camera"]
        return JSONResponse({"echo": nome, "volume": None if v is None else round(v * 100)})

    @m.custom_route("/api/announce", methods=["POST"])
    async def announce(req):
        b = await leggi(req)
        if b is None:
            return errore("unauthorized", 401)
        BRIDGE["calls"].append(("announce", b))
        BRIDGE["announces"].append(b)
        return risposta({"played": not BRIDGE["dnd"], **({"error": BRIDGE["muto"]} if BRIDGE["muto"] else {})})

    @m.custom_route("/api/notify", methods=["GET", "POST"])
    async def notify(req):
        b = await leggi(req)
        if b is None:
            return errore("unauthorized", 401)
        BRIDGE["calls"].append(("notify", b))
        if BRIDGE["muto"]:
            return errore("notifiche non disponibili", 500)
        if b.get("action", "add") == "add":
            BRIDGE["notifies"].append(b)
        return risposta({"notifications": BRIDGE["notifies"]})

    @m.custom_route("/api/timers", methods=["GET", "POST"])
    async def timers(req):
        b = await leggi(req)
        if b is None:
            return errore("unauthorized", 401)
        BRIDGE["calls"].append(("timers", b))
        if b.get("echo") not in (None, "", ECHO_NOME, "Echo Camera", "all"):
            return errore(f"Echo sconosciuto: {b['echo']}")
        azione = b.get("action", "start" if req.method == "POST" else "list")
        BRIDGE["timers"] = [t for t in BRIDGE["timers"] if t.get("_fine", 1e12) > time.time()]  # scaduti: spariscono
        for t in BRIDGE["timers"]:
            if t.get("_fine") and t["active"]:
                t["seconds_left"] = max(0, round(t["_fine"] - time.time()))
        if azione == "list" and b.get("echo") == "all":
            return JSONResponse({"all": True, "results": [{"echo": ECHO_NOME, "timers": BRIDGE["timers"]}]})
        if azione == "start":
            if not b.get("seconds"):
                return errore("manca seconds")
            t = {
                "id": f"t{len(BRIDGE['calls'])}",
                "name": b.get("name", ""),
                "total_seconds": int(b["seconds"]),
                "seconds_left": int(b["seconds"]),
                "active": True,
                "_fine": time.time() + int(b["seconds"]),
            }
            BRIDGE["timers"].append(t)
            return risposta({"timers": [t]})
        if azione == "cancel":
            tolti = [t for t in BRIDGE["timers"] if b.get("all") or b.get("name") in (t["id"], t["name"])]
            BRIDGE["timers"] = [t for t in BRIDGE["timers"] if t not in tolti]
            return risposta({"timers": tolti})
        return risposta({"timers": BRIDGE["timers"]})

    @m.custom_route("/api/alarms", methods=["GET", "POST"])
    async def alarms(req):
        b = await leggi(req)
        if b is None:
            return errore("unauthorized", 401)
        BRIDGE["calls"].append(("alarms", b))
        azione = b.get("action", "set" if req.method == "POST" else "list")
        if azione == "list" and b.get("echo") == "all":
            return JSONResponse({"all": True, "results": [{"echo": ECHO_NOME, "alarms": BRIDGE["alarms"]}]})
        if azione == "set":
            if not b.get("time"):
                return errore("manca time")
            a = {
                "id": f"a{len(BRIDGE['calls'])}",
                "name": b.get("name") or "Sveglia",
                "time": b["time"],
                "days": b.get("days") or [],
                "date": b.get("date"),
                "next": f"{b.get('date') or '2026-11-26'} {b['time']}",
            }
            BRIDGE["alarms"].append(a)
            return risposta({"alarms": [a]})
        if azione == "cancel":
            tolte = [a for a in BRIDGE["alarms"] if b.get("all") or b.get("name") in (a["id"], a["name"], a["time"])]
            BRIDGE["alarms"] = [a for a in BRIDGE["alarms"] if a not in tolte]
            return risposta({"alarms": tolte})
        return risposta({"alarms": BRIDGE["alarms"]})

    def stato_musica():
        mu = BRIDGE["music"]
        if mu["state"] == "playing" and time.time() - mu["start"] > 5 and not mu.get("live"):  # ogni brano dura 5 s
            mu["state"], mu["reason"] = "idle", "finished"
        if mu["state"] == "playing" and mu["url"] in BRIDGE["guasti"]:
            mu["state"], mu["reason"] = "idle", "error"
        sl = BRIDGE["sleep"]
        return {
            "state": mu["state"],
            **({"reason": mu.get("reason")} if mu["state"] == "idle" else {}),
            "title": mu["title"],
            "url": mu["url"],
            "position": round(time.time() - mu["start"]) if mu["state"] != "idle" else 0,
            "live": mu.get("live", False),
            "backend": "sendspin",
            "sleep": {"stops_at": "", "seconds_left": sl * 60, "fade_seconds": 30} if sl else None,
        }

    @m.custom_route("/api/music", methods=["GET", "POST"])
    async def music(req):
        b = await leggi(req)
        if b is None:
            return errore("unauthorized", 401)
        azione = b.get("action", "play" if b.get("url") else "status")
        if azione != "status":
            BRIDGE["calls"].append(("music", b))
        mu = BRIDGE["music"]
        if azione == "play":
            mu.update(
                state="playing",
                url=b["url"],
                title=b.get("title", ""),
                start=time.time(),
                headers=b.get("headers") or {},
                live=bool(b.get("live")),
            )
            if BRIDGE["legge"]:  # come ffmpeg: apre l'URL e lo legge fino in fondo
                BRIDGE["lettura"] = asyncio.create_task(_leggi_audio(b["url"]))
        elif azione == "pause":
            mu["state"] = "paused"
        elif azione == "resume":
            mu["state"], mu["start"] = "playing", time.time()
        elif azione == "stop":
            mu["state"], mu["reason"] = "idle", "stopped"
        elif azione == "sleep":
            BRIDGE["sleep"] = float(b.get("minutes") or 0) or None
        return risposta(stato_musica())

    return m.streamable_http_app()


bridge_app = _bridge_mcp()
