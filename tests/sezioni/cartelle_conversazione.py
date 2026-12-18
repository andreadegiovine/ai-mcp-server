"""Test end-to-end: area cartelle_conversazione."""

from comune import (
    DATA,
    SENZA_ID,
    SMTP_LOG,
    W,
    check,
    codice,
    sezione,
    testo,
)


async def esegui(k):
    call, richiede_id, tools = k.call, k.richiede_id, k.tools
    # --- cartella per conversazione (parametro id_conversazione) ---
    sezione("cartelle_conversazione")
    sch = tools["file_scrivi"].inputSchema["properties"]
    check(
        "id_conversazione nello schema con descrizione, ctx nascosto",
        "id_conversazione" in sch and "sottocartella" in str(sch["id_conversazione"]) and "ctx" not in sch,
        sch,
    )
    t = testo(await call("file_scrivi", percorso="note.txt", contenuto="appunti chat 123", id_conversazione="chat-123"))
    check(
        "conv: file creato nella cartella della conversazione",
        "Creato note.txt" in t and (DATA / "workspace" / "chat-123" / "note.txt").read_text() == "appunti chat 123",
        t,
    )
    t = testo(await call("file_leggi", percorso="note.txt", id_conversazione="chat-123"))
    check("conv: lettura", "appunti chat 123" in t, t)
    t = testo(await call("file_leggi", percorso="note.txt", id_conversazione="altra-chat"))
    check("conv: un'altra conversazione non vede il file", "non trovato" in t, t)
    senza_id = sorted(
        n
        for n in (
            "terminale_esegui",
            "esegui_python",
            "file_leggi",
            "file_scrivi",
            "github_clona",
            "scarica_file",
        )
        if n in tools and n not in richiede_id
    )
    check("conv: id_conversazione obbligatorio nello schema dei tool del workspace", not senza_id, senza_id)
    facoltativo = [n for n in ("invia_email", "invia_whatsapp", "vedi_immagine") if n in richiede_id]
    check("conv: id facoltativo per email, WhatsApp e immagini", not facoltativo, facoltativo)
    for nome, argomenti in (
        ("terminale_esegui", {"comando": "pwd"}),
        ("file_leggi", {"percorso": "note.txt"}),
        ("esegui_python", {"codice": "print(1)"}),
    ):
        t = testo(await call(nome, id_conversazione=SENZA_ID, **argomenti))
        check(f"conv: {nome} senza id rifiutato con spiegazione", t.startswith("Manca id_conversazione"), t)
    # Scenario segnalato: repository creato dal terminale, poi lavoro con gli strumenti dei file nella stessa cartella
    t = testo(
        await call(
            "terminale_esegui",
            comando="git init -q clonato && echo progetto > clonato/README.md && ls clonato",
            id_conversazione="chat-clone",
        )
    )
    t2 = testo(await call("file_leggi", percorso="clonato/README.md", id_conversazione="chat-clone"))
    t3 = testo(await call("file_cerca", percorso="clonato", id_conversazione="chat-clone"))
    check(
        "conv: repository creato dal terminale visibile ai tool dei file",
        "README.md" in t and "non trovato" not in t2 and "README.md" in t3,
        (t, t2, t3),
    )
    t = testo(await call("file_cerca", id_conversazione="chat-123"))
    check(
        "conv: elenco relativo alla cartella",
        "Cartella della conversazione chat-123" in t and "note.txt" in t and "prog/" not in t,
        t,
    )
    t = testo(await call("file_cerca", id_conversazione="chat-nuova"))
    check(
        "conv: cartella creata se non esiste",
        "(vuota)" in t and (DATA / "workspace" / "chat-nuova").is_dir(),
        t,
    )
    t = testo(await call("file_leggi", percorso="../prog/app.py", id_conversazione="chat-123"))
    check(
        "conv: non si esce dalla cartella della conversazione",
        "fuori dal workspace della conversazione" in t,
        t,
    )
    t = testo(await call("file_leggi", percorso="note.txt", id_conversazione="../etc"))
    check("conv: ID non valido rifiutato", "ID conversazione non valido" in t, t)
    t = testo(await call("terminale_esegui", comando="pwd && echo $WORKSPACE && ls", id_conversazione="chat-123"))
    check(
        "conv: terminale parte dalla cartella della conversazione",
        t.count("/workspace/chat-123") == 2 and "note.txt" in t and "[cartella: ." in t,
        t,
    )
    t = testo(
        await call(
            "esegui_python",
            codice="open('da_python.txt','w').write('ok'); print('fatto')",
            id_conversazione="chat-123",
        )
    )
    check(
        "conv: python scrive nella cartella della conversazione",
        "fatto" in t and (DATA / "workspace" / "chat-123" / "da_python.txt").exists(),
        t,
    )
    t = testo(await call("file_cerca", regex="appunti", id_conversazione="chat-123"))
    check("conv: ricerca nei file", "note.txt:1:" in t, t)
    t = testo(
        await call(
            "file_modifica",
            percorso="note.txt",
            testo_vecchio="123",
            testo_nuovo="centoventitre",
            id_conversazione="chat-123",
        )
    )
    check("conv: modifica", "Modificato note.txt" in t, t)
    t = testo(
        await call(
            "invia_email",
            destinatario="io",
            testo="allegato locale",
            allegati=["note.txt"],
            id_conversazione="chat-123",
        )
    )
    t = testo(await call("invia_email", codice_conferma=codice(t), id_conversazione="chat-123"))
    m = [x[1] for x in SMTP_LOG if x[0] == "send"][-1]
    check(
        "conv: allegato preso dalla cartella della conversazione",
        "Email inviata" in t and [a.get_filename() for a in m.iter_attachments()] == ["note.txt"],
        t,
    )
    t = testo(await call("scarica_file", url=W + "/file.bin", id_conversazione="chat-123"))
    check(
        "conv: scarica_file nella cartella della conversazione",
        (DATA / "workspace" / "chat-123" / "file.bin").exists(),
        t,
    )
    r = await call("screenshot_pagina", url=W + "/articolo", id_conversazione="chat-123")
    check(
        "conv: screenshot nella cartella della conversazione",
        any((DATA / "workspace" / "chat-123" / "screenshot").glob("*.png")),
        testo(r),
    )
    t = testo(await call("terminale_esegui", comando="sleep 2", in_background=True, id_conversazione="chat-123"))
    t1 = testo(await call("terminale_processi", azione="lista", id_conversazione="chat-123"))
    t2 = testo(await call("terminale_processi", azione="lista", id_conversazione="chat-nuova"))
    check("conv: lista processi filtrata per conversazione", "sleep 2" in t1 and "Nessun processo" in t2, (t1, t2))
