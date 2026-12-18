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
