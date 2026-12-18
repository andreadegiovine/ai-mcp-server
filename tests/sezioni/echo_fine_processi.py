"""Test end-to-end: area echo_bridge."""

from comune import (
    ROOT,
    S,
    asyncio,
    check,
    mocks,
    os,
    sezione,
    sys,
    testo,
)


async def esegui(k):
    B, call = mocks.BRIDGE, k.call
    sezione("echo_bridge")
    t = testo(await call("terminale_esegui", comando="sleep 1", in_background=True, avvisa_al_termine=True))
    await asyncio.sleep(2.5)
    check(
        "fine del processo annunciata sull'Echo",
        "annuncerò" in t and any("sleep" in a["text"] and "correttamente" in a["text"] for a in B["announces"]),
        (t, B["announces"][-1:]),
    )
    import subprocess

    senza = subprocess.run(
        [sys.executable, str(ROOT / "mcp_server.py"), "--check"],
        env={**os.environ, "ECHO_BRIDGE_URL": "", "DATA_DIR": str(S / "senza-bridge")},
        capture_output=True,
        text=True,
        timeout=120,
    ).stdout
    check(
        "senza bridge: timer e musica disattivati",
        '"timer": false' in senza and '"music": false' in senza and "timer_imposta" not in senza,
        senza[:300],
    )
