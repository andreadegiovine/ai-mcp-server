"""Test end-to-end: area annunci."""

from comune import (
    check,
    sezione,
    srv,
)


async def esegui(k):
    # --- Annunci vocali: ogni tool espone meta.announcements al client ---
    sezione("annunci")
    elenco = await srv.mcp.list_tools()
    per_nome = {t.name: t for t in elenco}
    check(
        "ogni tool registrato è esposto via list_tools",
        set(per_nome) == set(srv.REGISTERED_TOOLS),
        set(per_nome) ^ set(srv.REGISTERED_TOOLS),
    )
    senza = [n for n, t in per_nome.items() if not (t.meta or {}).get("announcements")]
    check("ogni tool ha gli annunci nel meta", not senza, senza)
    malformati = [
        n
        for n, t in per_nome.items()
        for f in (t.meta or {}).get("announcements", [])
        if not isinstance(f, str) or not f.strip() or len(f) > 120
    ]
    check("annunci sono testo breve e non vuoto", not malformati, malformati)
    duplicati = [n for n, t in per_nome.items() if len(set((t.meta or {}).get("announcements", []))) < 2]
    check("ogni tool ha almeno due frasi distinte", not duplicati, duplicati)
