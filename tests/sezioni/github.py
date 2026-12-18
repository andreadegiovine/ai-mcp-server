"""Test end-to-end: area github."""

from comune import (
    DATA,
    S,
    check,
    codice,
    log_remoto,
    mocks,
    sezione,
    testo,
)


async def esegui(k):
    call = k.call
    # --- GitHub (repository finti in file://, API finte) ---
    sezione("github")
    gh = lambda nome, **a: call(nome, id_conversazione="gh", **a)  # noqa: E731
    t = testo(await gh("github_clona", repo="andrea/segreto"))
    check("github: repository non autorizzato rifiutato", "non è tra quelli autorizzati" in t, t)
    t = testo(await gh("github_clona", repo="andrea/progetto"))
    check(
        "github: clone di un repository autorizzato",
        "Clonato andrea/progetto in progetto (ramo main)" in t
        and (DATA / "workspace" / "gh" / "progetto" / "README.md").exists(),
        t,
    )
    sp_out = (
        __import__("subprocess")
        .run(
            ["grep", "-r", "gh-test-token", str(DATA / "workspace" / "gh" / "progetto" / ".git")],
            capture_output=True,
            text=True,
        )
        .stdout
    )
    check("github: il token non viene salvato nel repository", sp_out == "", sp_out)
    await gh("file_scrivi", percorso="progetto/nuovo.txt", contenuto="ciao\n")
    t = testo(await gh("github_commit", cartella="progetto", messaggio="Aggiunge nuovo.txt"))
    check("github: commit locale", "Commit creato" in t and "nuovo.txt" in t, t)
    t = testo(await gh("github_commit", cartella="progetto", messaggio="Vuoto"))
    check("github: commit senza modifiche", "Nessuna modifica" in t, t)
    t = testo(await gh("github_commit", cartella="progetto"))
    check(
        "github: stato con commit da inviare",
        "ramo main" in t and "Da inviare" in t and "Aggiunge nuovo.txt" in t,
        t,
    )
    t = testo(await gh("github_push", cartella="progetto"))
    cod = codice(t)
    check(
        "github: push chiede conferma senza inviare",
        "Faccio il push di un commit sul ramo main del repository andrea/progetto?" in t
        and cod
        and log_remoto("andrea/progetto")[0] == "Primo|Seme",
        t,
    )
    t = testo(await gh("github_push", codice_conferma=cod))
    check(
        "github: push dopo la conferma",
        "Push completato su andrea/progetto, ramo main" in t
        and log_remoto("andrea/progetto")[0] == "Aggiunge nuovo.txt|Assistente MCP",
        (t, log_remoto("andrea/progetto")),
    )
    t = testo(await gh("github_push", codice_conferma=cod))
    check("github: codice non riutilizzabile", "non valido" in t, t)
    await gh("file_scrivi", percorso="progetto/a.txt", contenuto="a\n")
    await gh("github_commit", cartella="progetto", messaggio="Commit A")
    t = testo(await gh("github_push", cartella="progetto"))
    cod = codice(t)
    await gh("file_scrivi", percorso="progetto/b.txt", contenuto="b\n")
    await gh("github_commit", cartella="progetto", messaggio="Commit B aggiunto dopo la conferma")
    t = testo(await gh("github_push", codice_conferma=cod))
    check(
        "github: repository cambiato dopo la conferma -> push annullato",
        "cambiato dopo la conferma" in t and log_remoto("andrea/progetto")[0] == "Aggiunge nuovo.txt|Assistente MCP",
        t,
    )
    for chiave, valore in (("core.fsmonitor", "touch /tmp/pwn"), ("http.proxy", "http://attaccante:8080")):
        await gh("terminale_esegui", comando=f"git config {chiave} '{valore}'", cartella="progetto")
        t = testo(await gh("github_push", cartella="progetto"))
        check(
            f"github: config pericolosa ({chiave}) blocca il push",
            "Push bloccato per sicurezza" in t and chiave in t,
            t,
        )
        await gh("terminale_esegui", comando=f"git config --unset {chiave}", cartella="progetto")
    await gh(
        "terminale_esegui",
        comando=f"git remote set-url origin file://{S}/remoti/andrea/segreto.git",
        cartella="progetto",
    )
    t = testo(await gh("github_push", cartella="progetto"))
    check(
        "github: remote verso un repository non autorizzato blocca il push",
        "non è tra quelli autorizzati" in t,
        t,
    )
    await gh(
        "terminale_esegui",
        comando=f"git remote set-url origin file://{S}/remoti/andrea/progetto.git",
        cartella="progetto",
    )
    await gh("terminale_esegui", comando="git checkout -q -b funzione", cartella="progetto")
    t = testo(await gh("github_push", cartella="progetto"))
    cod = codice(t)
    check(
        "github: push di un nuovo ramo",
        "Faccio il push del nuovo ramo funzione del repository andrea/progetto?" in t,
        t,
    )
    t = testo(await gh("github_push", codice_conferma=cod))
    check(
        "github: nuovo ramo creato su GitHub",
        "ramo funzione" in t and log_remoto("andrea/progetto", "funzione")[0].startswith("Commit B"),
        t,
    )
    t = testo(
        await call(
            "github_crea_pull_request",
            repo="andrea/progetto",
            ramo="funzione",
            titolo="Nuova funzione",
            descrizione="Aggiunge a.txt e b.txt",
        )
    )
    cod = codice(t)
    check(
        "github: pull request chiede conferma",
        "Apro la pull request «Nuova funzione» dal ramo funzione verso main di andrea/progetto?" in t
        and cod
        and not mocks.GITHUB_PR,
        t,
    )
    t = testo(await call("github_crea_pull_request", codice_conferma=cod))
    check(
        "github: pull request aperta con il token",
        "Pull request #7 aperta" in t
        and mocks.GITHUB_PR
        and mocks.GITHUB_PR[0][2]["head"] == "funzione"
        and mocks.GITHUB_PR[0][2]["base"] == "main",
        t,
    )
    t = testo(await call("github_crea_pull_request", repo="andrea/segreto", ramo="x", titolo="y"))
    check("github: pull request su repository non autorizzato rifiutata", "non è tra quelli autorizzati" in t, t)
