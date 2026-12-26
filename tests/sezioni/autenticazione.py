"""Test end-to-end: area autenticazione."""

import httpx
from comune import (
    check,
    sezione,
)


async def esegui(k):
    # --- auth ---
    sezione("autenticazione")
    async with httpx.AsyncClient() as c:
        r = await c.post("http://127.0.0.1:18000/", json={})
        check("auth: richiesta senza chiave rifiutata (401)", r.status_code == 401, r.status_code)
        r = await c.get("http://127.0.0.1:18000/health")
        check("health senza chiave ok", r.status_code == 200, r.text)
        d = r.json()
        check(
            "health: bridge, Home Assistant e browser funzionanti",
            d["stato"] == "ok" and d["servizi"] == dict.fromkeys(("bridge_echo", "home_assistant", "browser"), "ok"),
            d,
        )
        await _guasti(c)


async def _guasti(c):
    import nucleo.echo_bridge as n_echo
    import nucleo.salute as n_salute
    import tools.home_assistant as t_ha

    url, token = n_echo.ECHO_BRIDGE_URL, t_ha.HASS_TOKEN
    n_echo.ECHO_BRIDGE_URL, t_ha.HASS_TOKEN = "http://127.0.0.1:1", "token-sbagliato"
    r = await c.get("http://127.0.0.1:18000/health")
    check("health: risposta riusata per qualche secondo", r.json()["stato"] == "ok", r.text)
    n_salute._ultimo = None
    r = await c.get("http://127.0.0.1:18000/health")
    n_echo.ECHO_BRIDGE_URL, t_ha.HASS_TOKEN = url, token
    n_salute._ultimo = None
    d = r.json()
    check(
        "health: guasti segnalati, senza indirizzi né token",
        r.status_code == 200
        and d["stato"] == "degradato"
        and d["servizi"]["bridge_echo"] == "non raggiungibile"
        and d["servizi"]["home_assistant"] == "token rifiutato"
        and "127.0.0.1" not in r.text
        and "token-sbagliato" not in r.text,
        r.text,
    )
