"""Test end-to-end: area rubrica_email_whatsapp."""

from comune import (
    CONV_TEST,
    DATA,
    SMTP_LOG,
    W,
    asyncio,
    check,
    codice,
    mocks,
    sezione,
    testo,
)

import nucleo.invii as n_invii
import tools.email_smtp as t_email
import tools.whatsapp as t_wa


async def esegui(k):
    call = k.call
    # --- rubrica, email, whatsapp (conferma in chat) ---
    sezione("rubrica_email_whatsapp")
    t = testo(await call("rubrica"))
    check("rubrica vuota", "Nessun contatto" in t, t)
    t = testo(
        await call(
            "invia_email",
            destinatario="io",
            oggetto="Perdita d'acqua",
            testo="Gentile amministratore, segnalo una perdita.",
        )
    )
    check(
        "email: senza indirizzo chiede a quale email",
        "A quale indirizzo email te la mando?" in t and "rubrica(azione='salva', nome='io'" in t,
        t,
    )
    t = testo(await call("rubrica", azione="salva", nome="io", email="non-valida"))
    check("rubrica: email non valida", "non valido" in t, t)
    t = testo(await call("rubrica", azione="salva", nome="io", email="andrea@example.com"))
    check("rubrica: salva email utente", "andrea@example.com" in t, t)
    t = testo(
        await call(
            "invia_email",
            destinatario="me",
            oggetto="Perdita d'acqua",
            testo="Gentile amministratore, segnalo una perdita.",
            allegati=[W + "/img/pasta.png"],
        )
    )
    cod = codice(t)
    check(
        "email: chiede conferma 'Mando la mail a ...?' senza inviare",
        "Mando la mail a andrea@example.com?" in t and cod and not any(x[0] == "send" for x in SMTP_LOG),
        t,
    )
    t = testo(await call("invia_email", codice_conferma=cod))
    inviati = [x[1] for x in SMTP_LOG if x[0] == "send"]
    check("email: inviata dopo conferma", "Email inviata a andrea@example.com" in t and len(inviati) == 1, t)
    m = inviati[-1]
    allegati_m = [(a.get_filename(), a.get_content_type()) for a in m.iter_attachments()]
    check(
        "email: intestazioni, STARTTLS, login e allegato immagine",
        m["To"] == "andrea@example.com"
        and m["Subject"] == "Perdita d'acqua"
        and ("starttls",) in SMTP_LOG
        and ("login", "bot@test.it") in SMTP_LOG
        and allegati_m == [("pasta.png", "image/png")],
        (dict(m.items()), allegati_m),
    )
    t = testo(await call("invia_email", codice_conferma=cod))
    check("email: codice non riutilizzabile", "non valido" in t, t)
    t = testo(await call("invia_email", codice_conferma="ABC123"))
    check("email: codice inventato rifiutato", "non valido" in t, t)
    t = testo(await call("invia_email", destinatario="amministratore condominio", testo="Buongiorno"))
    check(
        "email: contatto sconosciuto -> chiede l'indirizzo",
        "Qual è l'indirizzo email di amministratore condominio?" in t,
        t,
    )
    await call("rubrica", azione="salva", nome="Amministratore Condominio", email="admin@condominio.it")
    t = testo(await call("invia_email", destinatario="amministratore", testo="Buongiorno"))
    check(
        "email: contatto trovato per nome parziale",
        "Mando la mail a amministratore condominio all'indirizzo admin@condominio.it?" in t,
        t,
    )
    t = testo(await call("invia_email", destinatario="io", testo="x", allegati=["note.txt"]))
    check("email: allegato locale senza id_conversazione rifiutato", "Manca id_conversazione" in t, t)
    t = testo(
        await call("invia_email", destinatario="io", testo="x", allegati=["/etc/passwd"], id_conversazione=CONV_TEST)
    )
    check("email: allegati fuori workspace bloccati", "fuori dal workspace" in t, t)
    t_email.SMTP_PASSWORD = "sbagliata"
    t = testo(await call("invia_email", destinatario="io", testo="prova"))
    t = testo(await call("invia_email", codice_conferma=codice(t)))
    check("email: credenziali errate -> messaggio chiaro", "password per le app" in t, t)
    t_email.SMTP_PASSWORD = "pw"

    t = testo(
        await call("invia_whatsapp", destinatario="io", testo="Ecco le immagini", immagini=[W + "/img/pasta.png"])
    )
    check(
        "whatsapp: senza numero chiede a quale numero",
        "A quale numero WhatsApp te lo mando?" in t and "telefono=" in t,
        t,
    )
    t = testo(await call("rubrica", azione="salva", nome="io", telefono="340 343 4334"))
    check(
        "rubrica: numero normalizzato, email mantenuta",
        "telefono 3403434334" in t and "andrea@example.com" in t,
        t,
    )
    t = testo(
        await call("invia_whatsapp", destinatario="io", testo="Ecco le immagini", immagini=[W + "/img/pasta.png"])
    )
    cod = codice(t)
    check(
        "whatsapp: chiede conferma 'Mando il messaggio ... al numero ...?'",
        "Mando il messaggio con un'immagine al numero 3403434334?" in t and cod and not mocks.WA,
        t,
    )
    t = testo(await call("invia_whatsapp", codice_conferma=cod))
    import base64 as b64

    check(
        "whatsapp (OpenWA): testo + immagine base64 sui percorsi della sessione",
        "inviato al numero 3403434334" in t
        and len(mocks.WA) == 2
        and mocks.WA[0][0] == "/api/sessions/3f6c1a2e-sessione/messages/send-text"
        and mocks.WA[0][1] == {"chatId": "393403434334@c.us", "text": "Ecco le immagini"}
        and mocks.WA[1][0].endswith("/messages/send-image")
        and mocks.WA[1][1]["mimetype"] == "image/png"
        and b64.b64decode(mocks.WA[1][1]["base64"])[:4] == b"\x89PNG",
        (t, [x[0] for x in mocks.WA]),
    )
    t = testo(await call("invia_whatsapp", destinatario="+44 7700 900123", testo="ciao"))
    check("whatsapp: numero estero", "al numero +447700900123?" in t, t)
    t_wa.OPENWA_SESSION_ID = "sbagliata"
    t = testo(await call("invia_whatsapp", destinatario="io", testo="x"))
    t = testo(await call("invia_whatsapp", codice_conferma=codice(t)))
    check(
        "whatsapp (OpenWA): sessione inesistente -> messaggio chiaro",
        "non trova la sessione 'sbagliata'" in t,
        t,
    )
    t_wa.OPENWA_SESSION_ID, t_wa.OPENWA_API_KEY = "3f6c1a2e-sessione", "chiave-errata"
    t = testo(await call("invia_whatsapp", destinatario="io", testo="x"))
    t = testo(await call("invia_whatsapp", codice_conferma=codice(t)))
    check("whatsapp (OpenWA): chiave errata -> messaggio chiaro", "OPENWA_API_KEY" in t, t)
    t_wa.OPENWA_API_KEY = "owa-key"
    check(
        "invii registrati nel log",
        (DATA / "invii.log").read_text().count("\n") == 2,
        (DATA / "invii.log").read_text(),
    )
    await _invii_falliti(call)
    t = testo(await call("rubrica", nome="condominio"))
    check("rubrica: cerca per nome", "admin@condominio.it" in t and "1 contatti" in t, t)
    t = testo(await call("rubrica", azione="elimina", nome="Amministratore Condominio", campo="email"))
    check("rubrica: elimina solo un campo", "Rimosso il campo email" in t, t)
    t = testo(await call("rubrica", azione="elimina", nome="Amministratore Condominio"))
    t2 = testo(await call("rubrica", nome="condominio"))
    check("rubrica: elimina contatto", "eliminato" in t and "Nessun contatto" in t2, (t, t2))


async def _invii_falliti(call):
    """Nomi degli allegati nella domanda, tempo minimo per il sì, invii interrotti."""
    a_me = dict(destinatario="io", testo="Ciao")
    t = testo(await call("invia_email", **a_me, allegati=[W + "/img/pasta.png"]))
    check("email: nome dell'allegato nella domanda", "In allegato: pasta.png." in t.split("Anteprima")[0], t)

    n = len([x for x in SMTP_LOG if x[0] == "send"])
    n_invii.CONFERMA_MIN_SECONDI = 1
    cod = codice(testo(await call("invia_email", **a_me)))
    t = testo(await call("invia_email", codice_conferma=cod))
    check(
        "conferma usata subito dopo la domanda: rifiutata",
        "senza aspettare la risposta" in t and len([x for x in SMTP_LOG if x[0] == "send"]) == n,
        t,
    )
    await asyncio.sleep(1.1)
    t = testo(await call("invia_email", codice_conferma=cod))
    check("conferma dopo il tempo per rispondere: accettata", "Email inviata" in t, t)

    cod = codice(testo(await call("invia_email", **a_me)))
    await asyncio.sleep(1.1)
    t_email.SMTP_PASSWORD = "sbagliata"
    t = testo(await call("invia_email", codice_conferma=cod))
    t_email.SMTP_PASSWORD = "pw"
    t = testo(await call("invia_email", codice_conferma=codice(t)))
    check("email non partita: si riprova senza nuova conferma", "Email inviata" in t, t)
    n_invii.CONFERMA_MIN_SECONDI = 0

    originale = t_email.smtplib.SMTP.send_message

    def interrotto(self, msg):
        raise TimeoutError("timed out")

    t_email.smtplib.SMTP.send_message = interrotto
    t = testo(await call("invia_email", codice_conferma=codice(testo(await call("invia_email", **a_me)))))
    t_email.smtplib.SMTP.send_message = originale
    check("email forse partita: avvisa e non offre di ripetere", "potrebbe essere partita" in t and not codice(t), t)

    prima, vero = len(mocks.WA), t_wa._openwa_invia

    def seconda_immagine(azione, corpo):
        if len(mocks.WA) - prima == 2 and not guasto["riparato"]:
            raise n_invii.InvioNonPartito("Gateway WhatsApp (OpenWA) non raggiungibile.")
        vero(azione, corpo)

    guasto = {"riparato": False}
    t_wa._openwa_invia = seconda_immagine
    try:
        t = testo(await call("invia_whatsapp", **a_me, immagini=[W + "/img/pasta.png", W + "/img/pasta.png?2"]))
        t = testo(await call("invia_whatsapp", codice_conferma=codice(t)))
        registro = (DATA / "invii.log").read_text()
        check(
            "whatsapp interrotto a metà: detto e registrato cosa è partito",
            "il testo e 1 immagini su WhatsApp sono già arrivati" in t and "invio incompleto" in registro,
            t,
        )
        guasto["riparato"] = True
        t = testo(await call("invia_whatsapp", codice_conferma=codice(t)))
    finally:
        t_wa._openwa_invia = vero
    inviati = [x[0].rsplit("/", 1)[1] for x in mocks.WA[prima:]]
    check(
        "whatsapp ripreso: parte solo la parte mancante",
        inviati == ["send-text", "send-image", "send-image"] and "inviato" in t,
        (inviati, t),
    )
