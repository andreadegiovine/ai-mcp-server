"""Test end-to-end: area rete."""

from comune import (
    asyncio,
    check,
    n_rete,
    sezione,
)

import nucleo.server as n_server


async def esegui(k):
    # --- anti DNS rebinding: la connessione usa l'IP verificato ---
    sezione("rete")
    import socket as sk

    originale_gai = sk.getaddrinfo
    risposte = {"rebind.test": ["93.184.216.34", "93.184.216.34", "127.0.0.1"]}

    def gai_finto(host, *a, **k):
        if host == "sito.test":
            return [(sk.AF_INET, sk.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]
        if host in risposte:
            ip = risposte[host].pop(0) if len(risposte[host]) > 1 else risposte[host][0]
            return [(sk.AF_INET, sk.SOCK_STREAM, 6, "", (ip, 0))]
        return originale_gai(host, *a, **k)

    sk.getaddrinfo = gai_finto
    try:
        n_rete.WEB_ALLOW_PRIVATE_URLS = True
        dati, _, _ = await asyncio.to_thread(n_rete.http_get, "http://sito.test:18080/file.bin")
        check("rete: connessione all'IP verificato con header Host originale", len(dati) == 1000, len(dati))
        n_rete.WEB_ALLOW_PRIVATE_URLS = False
        try:
            await asyncio.to_thread(n_rete.http_get, "http://rebind.test:18080/file.bin", timeout=3)
            esito = "scaricato (rebinding riuscito!)"
        except Exception as e:
            esito = type(e).__name__
        check(
            "rete: DNS rebinding bloccato (niente connessione all'IP locale della terza risoluzione)",
            "scaricato" not in esito,
            esito,
        )
        try:
            await asyncio.to_thread(n_rete.http_get, "http://sito.test:18080/file.bin")
            esito = "consentito"
        except n_server.UserError as e:
            esito = str(e)
        check("rete: nome che risolve in rete locale rifiutato", "rete locale" in esito, esito)
    finally:
        sk.getaddrinfo = originale_gai
        n_rete.WEB_ALLOW_PRIVATE_URLS = False
        n_rete._CACHE_HOST.clear()

    # proxy filtrante del browser: ogni connessione verificata, anche se il nome cambia risposta DNS
    from nucleo.proxy_rete import PROXY as n_proxy

    await n_proxy.avvia()
    esiti = []
    for destinazione in ("CONNECT 192.168.1.1:443", "CONNECT localhost:22", "GET http://10.0.0.5/ "):
        r_p, w_p = await asyncio.open_connection("127.0.0.1", n_proxy.porta_tcp)
        w_p.write(f"{destinazione.strip()} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        await w_p.drain()
        esiti.append((await r_p.read(200)).decode(errors="replace").split("\r\n", 1)[0])
        w_p.close()
    check(
        "proxy del browser: rete locale rifiutata a ogni connessione",
        all("403" in e for e in esiti),
        esiti,
    )
