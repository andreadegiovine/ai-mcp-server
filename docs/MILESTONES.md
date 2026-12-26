# Milestones

Registro delle attività svolte sul progetto e dei prossimi passi. Le voci più recenti sono in alto: aggiungi una nuova sezione a ogni sessione di lavoro.

Legenda: ✅ completato · 🔄 in corso · ⏳ da fare · 💡 idea da valutare

---

## 2026-12-26 · Eventi dal bridge Echo

### Attività svolte
- ✅ `POST /echo/events` (`nucleo/eventi_echo.py`): token nell'indirizzo con `ECHO_EVENTI_TOKEN`; senza token solo dalla rete interna, mai da un proxy
- ✅ registro dei gestori per (tipo, evento); eventi sconosciuti accettati e ignorati con una riga nel log
- ✅ musica: `finished` ed `error` fanno partire subito il controllo della coda che già c'era, con lo stesso lock; quello ogni 2 secondi resta
- ✅ brano interrotto: un nuovo tentativo dal punto in cui era arrivato, con un indirizzo nuovo; la coda si ferma dopo 3 brani falliti di fila anche se l'audio non si trova
- ✅ `cancelled`: annullati solo i processi in background recenti di quell'Echo
- ✅ allarmi (fumo, vetro rotto): avviso nel log e punto dove collegare una notifica
- ✅ test (509 controlli), README

### Problemi trovati e corretti
- una richiesta annullata dal client lasciava in esecuzione il comando del terminale in primo piano
- "stop" mentre si preparava il brano successivo: il brano partiva lo stesso

### Prossimi passi
- 💡 notifica per gli allarmi sentiti dall'Echo

---

## 2026-12-26 · Brani molto lunghi: niente più lettura diretta da YouTube

### Problema trovato
- una ninna nanna di 4 ore (233 MB) superava `MUSICA_MAX_MB` ed era letta dal bridge direttamente da YouTube: la connessione si bloccava e la barra scorreva senza audio

### Attività svolte
- ✅ `MUSICA_MAX_MB` da 200 a 500
- ✅ brani oltre il limite, o con poco spazio sul disco: passano dal server a blocchi di 1 MB, richiesti di nuovo se si fermano
- ✅ indirizzo di YouTube rinnovato se scade durante il brano
- ✅ sorgente che rifiuta una seconda connessione: si aspetta subito il download, senza insistere
- ✅ log: come arriva ogni brano (rete locale, a blocchi, diretto); test (478 controlli), README

### Prossimi passi
- ⏳ ai-echo-dot-bridge: tempo massimo di attesa in ffmpeg, per la radio

---

## 2026-12-25 · Brani scaricati sul server e serviti al bridge in rete locale

### Problema
- il bridge leggeva l'audio da YouTube al ritmo della riproduzione, con circa un secondo di margine: un rallentamento di internet si sentiva

### Attività svolte
- ✅ `nucleo/brani_locali.py`: download a blocchi con ripresa, brano leggibile mentre si scarica, letture lontane prese dalla sorgente
- ✅ brano successivo scaricato appena è completo quello in corso; sul disco restano solo questi due
- ✅ rotta `/musica/<token>` senza chiave API, protetta da un codice casuale
- ✅ ritorno automatico all'indirizzo di YouTube se il brano non si può scaricare o se il bridge non raggiunge il server
- ✅ arresto del server entro pochi secondi anche con un brano in corso
- ✅ `MUSICA_DOWNLOAD`, `MUSICA_URL_LOCALE`, `MUSICA_MAX_MB`; test (469 controlli, nuova area `musica_locale`), README

### Prossimi passi
- ⏳ prova con YouTube e con l'Echo veri

---

## 2026-12-24 · Spegnimento programmato della musica e dati per gli Echo con schermo

### Problemi trovati
- allo scadere dello spegnimento programmato il bridge fermava la musica, ma il server credeva finito il brano e faceva partire il successivo
- l'Echo Show sa mostrare copertina, titolo, artista e tempo, ma riceveva solo l'audio

### Attività svolte
- ✅ il brano successivo parte solo se quello in corso è finito o non si apre (`reason` del bridge); se la musica è stata fermata la coda si chiude
- ✅ brano che non si apre: saltato subito invece che dopo 45 secondi, coda chiusa dopo 3 di fila
- ✅ stato del bridge letto solo quando non sta partendo un altro brano
- ✅ `play` con `artist`, `album`, `duration` e `image`; `title` è il solo titolo, senza etichette; logo della stazione per la radio (scartato se punta a un indirizzo privato)
- ✅ test (441 controlli), README

### Prossimi passi
- ⏳ ai-echo-dot-bridge: passare questi dati allo schermo dell'Echo (metadati e copertina Sendspin), spostamento nel brano
- 💡 tasti precedente e successivo sullo schermo: serve un indirizzo che riceva gli eventi del bridge

---

## 2026-12-24 · Volume dell'Echo anche senza musica

### Problemi trovati
- `musica_controlla` rifiutava il volume («Nessuna riproduzione avviata») se il server non aveva avviato la musica dall'ultimo riavvio
- con il volume non leggibile il server lo dava per 50%: "alza" poteva partire da un valore sbagliato

### Attività svolte
- ✅ `volume`, `alza_volume` e `abbassa_volume` funzionano sempre: sull'Echo che suona, altrimenti su quello della richiesta
- ✅ volume letto da `GET /api/volume` del bridge, che conosce l'ultimo Echo usato; con un bridge precedente si ripiega su `GET /api/echos`
- ✅ volume non noto: errore chiaro invece del 50% presunto; un livello preciso si imposta comunque
- ✅ test (433 controlli), README

---

## 2026-12-22 · Musica più veloce e risposte brevi

### Problemi trovati
- dalla richiesta all'avvio della musica passavano circa 30 secondi: ricerca, ricerca dell'Echo e indirizzo audio una dopo l'altra, yt-dlp che a ogni brano scaricava anche i manifest DASH e HLS e ricalcolava player e firma, YouTube Music inizializzato alla prima richiesta
- dopo un comando musicale il modello improvvisava risposte lunghe

### Attività svolte
- ✅ ricerca del brano e dell'Echo in parallelo; YouTube Music preparato all'avvio
- ✅ yt-dlp senza manifest DASH/HLS e con cache su disco (`DATA_DIR/cache/yt-dlp`)
- ✅ cache delle ricerche (`MUSICA_CACHE_ORE`, default 6) e degli indirizzi audio (fino a 15 minuti dalla scadenza; scartati se il brano non parte)
- ✅ indirizzo del brano successivo ricavato mentre suona quello in corso
- ✅ riga `[musica] tempi:` nel log con ricerca, indirizzo audio, avvio sul bridge e totale
- ✅ `musica_riproduci`, `musica_controlla` e `radio`: frase breve da dire all'utente in fondo al risultato
- ✅ test (420 controlli), README

- ✅ volume sulla scala dell'Echo: un valore da 0 a 10 vale dieci volte tanto (2 = 20%), il volume letto viene detto da 0 a 10 (424 controlli)

### Decisioni prese
- nomi, descrizioni e parametri degli strumenti invariati: la frase è nel risultato, non nella descrizione
- per lo stato la frase vale solo se l'utente chiede cosa sta suonando; per prossimi brani e volume il modello usa i dettagli

---

## 2026-12-20 · Avanzamento dal vivo dei tool lunghi

### Problemi trovati
- i tool lunghi (ricerche, download, comandi, documenti, Home Assistant, posta...) non davano segni di vita fino alla risposta: in Open WebUI la riga di stato restava ferma
- con `ENABLE_ELICITATION=false` le risposte erano JSON semplice (`json_response=True`): eventuali notifiche durante l'esecuzione di un tool sarebbero andate perse

### Attività svolte
- ✅ `nucleo/avanzamento.py`: notifiche MCP `notifications/progress` con messaggio iniziale (progress=0), passi con `avanza()` anche dai thread, al massimo una al secondo, tempo trascorso ogni 10 secondi senza passi nuovi, progress sempre crescente, total solo se noto, messaggi brevi e senza segreti, errori di invio ignorati
- ✅ decoratore `@tool(..., avanzamento="…")` e parametro `ctx` in 25 tool: ricerca, pagine web, screenshot, download, navigazione, immagini, file e documenti (pagine, OCR, LibreOffice), ricerca nei file, terminale e Python, ambienti, GitHub (clone, push, pull request), storico di Home Assistant, riepilogo, meteo, calendario, posta, musica, radio, domande all'utente, email, WhatsApp; anche le attese di conferma lo segnalano
- ✅ risposte sempre in streaming (SSE), anche con `ENABLE_ELICITATION=false` (che resta senza sessione)
- ✅ nomi, descrizioni, schemi, annotazioni e `meta` invariati, verificati da un test contro l'istantanea `tests/dati/strumenti.json`
- ✅ test con un client MCP che passa `progress_callback` (download, comando lungo, regole di frequenza e attesa, errori di invio, server senza sessione); README: sezione «Avanzamento dal vivo» (413 controlli)

### Decisioni prese
- l'ultimo passo di un'operazione che finisce entro un secondo dal precedente non viene inviato: la risposta del tool arriva subito dopo
- nei messaggi solo frasi fisse, numeri, nomi di file e nomi dei siti: mai query, output, testi scritti o URL completi

---

## 2026-12-18 · File della conversazione nel browser e link aperti dal browser

### Problemi trovati
- il browser dell'agente rifiuta `file://` e gli indirizzi locali: un mock HTML creato dall'agente non si poteva leggere né fotografare
- i link ai file (ora in HTTPS tramite nginx) scaricavano sempre i documenti, anche quelli che il browser sa mostrare (markdown, CSV, HTML, codice)

### Attività svolte
- ✅ `naviga_apri`, `screenshot_pagina` e `leggi_pagina_web` aprono i file della cartella della conversazione (percorso, cartella con `index.html` o `file://`) su un indirizzo interno (`https://workspace.invalid`) servito dal server: funzionano CSS, script, immagini e link relativi, senza rete e senza esporre nulla; confinamento alla cartella (anche con i symlink), solo GET, `BROWSER_FILE_MAX_MB`
- ✅ link ai file serviti sempre `inline`: decide il browser se mostrarli o scaricarli; testi e codice come `text/plain`; pagine HTML con gli script attivi in una sandbox con origine opaca (nessun accesso al server, risorse esterne solo in HTTPS); una risorsa relativa (`stile.css`) risponde 404 invece di restituire la pagina
- ✅ README: link in HTTPS con `MCP_URL_PUBBLICO` quando OpenWebUI è in HTTPS; test (398 controlli, nuova area `browser_locale`)

### Decisioni prese
- `MCP_URL_PUBBLICO` resta: il server MCP vede solo l'indirizzo con cui lo chiama il backend di OpenWebUI, mai quello del browser dell'utente
- niente accesso ai server di sviluppo nella sandbox per ora: l'agente apre la versione statica generata

---

## 2026-12-18 · Revisione di sicurezza e risorse, strumenti accorpati e nuovi strumenti

### Problemi trovati nell'analisi del codice
- serrature e garage si sbloccavano con `conferma=true`, un parametro che il modello poteva passare da solo; l'eliminazione di un evento del calendario non chiedeva conferma
- i codici di conferma valevano in qualunque conversazione
- il terminale condivideva la rete del server: dalla sandbox si raggiungevano Home Assistant, il router e gli altri dispositivi della LAN
- nessun limite a output, file scritti e log dei processi in background; nessun limite di memoria al servizio; le cartelle delle conversazioni non venivano mai cancellate
- il browser poteva essere portato in rete locale con un DNS che cambia risposta tra il controllo e la connessione
- i timer creati o annullati a voce direttamente con Alexa non risultavano al server
- `file_leggi` restituiva fino a 60.000 caratteri; la memoria si leggeva solo per intero
- token e password nei comandi del terminale finivano nei log; i link ai file non erano revocabili; la suite di test era un unico file di oltre 2000 righe
- 57 strumenti, molti simili tra loro: troppi per un modello locale

### Attività svolte
- ✅ **Conferme**: serrature, allarmi, garage e cancelli con `codice_conferma` (o modulo interattivo); eliminazione degli eventi del calendario con conferma; codici legati alla conversazione (`id_conversazione`)
- ✅ **Rete separata del terminale** (`TERMINAL_RETE=filtrata`): la sandbox non ha più la rete del server; esce solo dal nuovo proxy filtrante (`nucleo/proxy_rete.py`), che applica le regole anti-SSRF e si collega all'IP verificato. Anche il browser passa da lì (anti DNS rebinding); `BROWSER_PROXY` diventa il proxy a monte
- ✅ **Risorse**: `TERMINAL_MAX_FILE_MB`, output con inizio e fine, log dei processi entro `TERMINAL_MAX_LOG_MB`, `MemoryMax`/`TasksMax` nel servizio systemd, pulizia delle conversazioni inattive (`PULIZIA_GIORNI_CONVERSAZIONI`)
- ✅ **Timer sincronizzati con gli Echo**: `timer_gestisci` legge timer e sveglie dal bridge, mostra quelli creati a voce, toglie quelli annullati sull'Echo
- ✅ **Letture più leggere**: `file_leggi` a 150 righe e `FILE_LEGGI_MAX_CARATTERI`; memoria con ricerca per pertinenza e le voci recenti nelle istruzioni del server
- ✅ **Minori**: segreti mascherati in tutti i log, revoca dei link (`link_file(revoca=true)`), test divisi in `tests/sezioni/` (eseguibili anche per area)
- ✅ **Accorpamenti** (da 57 a 41 strumenti; con i 9 nuovi sono 50): `memoria`, `rubrica`, `timer_gestisci`, `musica_controlla` (stato e coda), `naviga_azione` (stato, chiudi), `calendario_salva_evento` ed elenco dei calendari in `calendario_eventi`, `file_cerca` (elenco), `cerca_online(tipo=web|notizie|immagini)`, panoramica in `hass_cerca_entita`, stato del repository in `github_commit`
- ✅ **Nuovi strumenti**: `annuncia`, `radio` (radio-browser.info, in diretta sull'Echo), `riepilogo_giornata`, `liste` (todo di Home Assistant), `hass_programma` (azioni a orario con le stesse regole e conferme), `hass_telecamera`, `posta` (IMAP in sola lettura), `notifica_telefono`, `registro_attivita`
- ✅ Test: **387/387 controlli superati**

### Decisioni prese
- Rete separata con un proxy invece di pasta/slirp4netns: da soli non bloccano la rete locale
- Non fatti, su indicazione dell'utente: chiave API obbligatoria, isolamento tra più utenti, ricerca Google tramite API, lettore musicale per Echo separati, profili di strumenti
- Le azioni programmate ricontrollano le regole all'esecuzione e non partono se il server era spento da più di un'ora all'orario previsto

### Prossimi passi
- ⏳ Ricopiare il servizio systemd sul container (limiti di memoria) e verificare che `git`, `pip` e `npm` funzionino con la rete filtrata
- ⏳ Provare dal vivo radio, annunci, liste, telecamere, posta e notifiche sul telefono

---

## 2026-12-17 · Storico di Home Assistant: periodi liberi e statistiche a lungo termine

### Problemi trovati
- `hass_storico` copriva al massimo le ultime 168 ore (7 giorni), sempre fino ad "adesso": niente periodi passati precisi
- lo storico veniva chiesto con `no_attributes`, quindi Home Assistant non restituiva l'unità di misura e i valori uscivano senza "°C" o "kWh"; il mock dei test restituiva comunque gli attributi e nascondeva il difetto
- le statistiche a lungo termine (conservate senza scadenza) non erano usate

### Attività svolte
- ✅ **Unità di misura**: tolto `no_attributes` (con `minimal_response` gli attributi arrivano solo nel primo punto); se manca, si legge dallo stato attuale
- ✅ **Periodo libero**: parametri `inizio` e `fine` (date ISO, `18/11/2026 15:30`, `ieri`…), richiesta a Home Assistant con `end_time`; `ore` senza più il tetto di 168
- ✅ **Statistiche a lungo termine** via API WebSocket (`recorder/statistics_during_period`): oltre `HASS_STORICO_DETTAGLIO_GIORNI` (7) giorni, o se il recorder non ha più i dati; un valore per ora, giorno o mese; totale del periodo e picco per i contatori, media/min/max per le misure
- ✅ Nuova dipendenza `websockets` (requirements e lock)
- ✅ Mock di Home Assistant più fedele (attributi secondo `no_attributes`/`minimal_response`, periodo, recorder di 5 ore) e WebSocket finto con le statistiche; 10 nuovi controlli
- ✅ Test: **319/319 controlli superati**

### Decisioni prese
- Scelta automatica della fonte in base alla durata, senza un parametro in più per il modello
- Periodo massimo 10 anni; elenchi limitati agli ultimi 62 valori

---

## 2026-12-15 · Revisione della navigazione interattiva, degli annunci e delle cartelle di lavoro

### Problemi trovati nella revisione dei commit dall'11 al 14 dicembre
Riprodotti con uno script di prova prima di correggerli:
- i cookie della navigazione erano condivisi tra le conversazioni e con gli altri strumenti web, e salvati su disco in `browser_state.json`
- le sessioni inattive si chiudevano solo se la stessa conversazione richiamava lo strumento: le altre restavano aperte fino al riavvio
- `naviga_apri(screenshot=true)` salvava lo screenshot ma non restituiva l'immagine; il testo della pagina veniva letto due volte a ogni azione
- due aperture contemporanee nella stessa conversazione creavano due pagine, una mai chiusa
- messaggi d'errore incartati due volte ("Azione non riuscita: UserError: …")
- i test della navigazione non giravano in CI
- (segnalato dall'utente) il terminale chiamato senza `id_conversazione` lavorava nella radice del workspace, dove gli strumenti dei file chiamati con l'ID non arrivano
- l'agente poteva inviare moduli e dati a qualunque sito senza conferma
- un apostrofo nel nome di un campo ("Nome dell'utente") rompeva la ricerca del campo
- le pagine della navigazione si sommavano a quelle degli altri strumenti senza un limite documentato

### Attività svolte
- ✅ **Contesto del browser per conversazione**, mai salvato su disco; chiuso con la sessione
- ✅ **Pulizia automatica** delle sessioni inattive ogni minuto; chiusura di tutte le sessioni allo spegnimento del server
- ✅ **Screenshot restituito** da `naviga_apri`, una sola lettura della pagina per azione, creazione delle sessioni sotto lock, errori senza doppio messaggio
- ✅ **Conferma obbligatoria prima di inviare dati a un sito**: clic o Invio su un modulo in POST (anteprima dei campi con password nascoste), oppure richiesta diversa da GET che contiene testo scritto dall'agente (siti con `fetch`); stesso meccanismo di email e WhatsApp (modulo interattivo o codice monouso), invii registrati in `invii.log`
- ✅ **Ricerca dei campi** per etichetta, segnaposto, ruolo o nome senza costruire selettori a mano (apostrofi e virgolette funzionano); clic per ruolo o testo
- ✅ `NAVIGA_MAX_PAGINE` portato a 3 e documentato come limite delle sole sessioni di navigazione, in aggiunta a `BROWSER_MAX_PAGES`
- ✅ **Test della navigazione dentro la suite** (sezione `navigazione`, quindi anche in CI), con i casi riprodotti: cookie separati, pulizia automatica, screenshot, aperture concorrenti, conferma per moduli POST e `fetch`, codice monouso; tolto `tests/navigazione.py`
- ✅ **Annunci**: frasi "Preparo…" per gli strumenti che chiedono conferma (push, pull request, eliminazione eventi, comandi di Home Assistant), "Dò" corretto in "Do", tolto "Pusho"
- ✅ **Documentazione**: README (strumenti `naviga_*`, sezione Navigazione interattiva, variabili `NAVIGA_*`, Annunci vocali), `.env.example`, voci di questo registro corrette
- ✅ **`id_conversazione` obbligatorio** per terminale, Python, file, GitHub, download, screenshot, link e navigazione (campo richiesto nello schema; senza ID lo strumento risponde chiedendo di ripetere la chiamata). Prima, una chiamata senza ID lavorava nella radice del workspace: un repository clonato dal terminale non si ritrovava poi con gli strumenti dei file chiamati con l'ID. Per email, WhatsApp e `vedi_immagine` l'ID serve solo con file locali
- ✅ Test: **309/309 controlli superati**

### Decisioni prese
- Le ricerche (moduli in GET) e le richieste della pagina che non contengono testi scritti dall'agente (telemetria, caricamenti) non chiedono conferma: la conferma scatta solo quando partono dati scritti dall'agente o un modulo in POST
- Niente più cartella di lavoro "radice": ogni chiamata parte dalla cartella della conversazione, così terminale e file non possono divergere
- Limite noto: se una pagina invia in POST dati che l'agente non ha scritto (per esempio solo caselle spuntate) con `fetch`, la richiesta non viene fermata

### Prossimi passi
- ⏳ Proxy di llama.cpp: leggere `_meta.announcements` da `tools/list` e far dire una frase prima di ogni chiamata

---

## 2026-12-12 · Annunci vocali per i client voice (`meta.announcements`)

### Obiettivo
L'agente si usa a voce tramite gli Echo (oltre che in chat con OpenWebUI): prima di ogni chiamata a un tool serve una frase breve pronunciata dall'Echo, così l'utente sa cosa sta facendo l'agente.

### Attività svolte
- ✅ **Decoratore `@tool` con parametro `annunci`**: lista di frasi brevi passate al client nel campo `_meta` di ogni tool in `tools/list`, sotto la chiave `announcements` (`_meta` è il campo standard di MCP per i metadati aggiuntivi, la chiave è una convenzione del progetto)
- ✅ **Frasi per tutti i 57 tool**, approvate una a una (es. `cerca_online`: "Effettuo una ricerca online…", "Cerco sul web…"); fallback "Faccio una cosa…" per i tool senza annunci
- ✅ **Nuovo test nella suite** (sezione `annunci`): ogni tool è esposto nel meta, ha annunci non vuoti e brevi, almeno due frasi distinte
- ✅ Test: **260/260 controlli superati**

### Decisioni prese
- Chiave del meta in inglese (`announcements`); i client che non la conoscono la ignorano

---

## 2026-12-11 · Nuovo tool di navigazione web con sessione browser persistente

### Obiettivo
Navigare come un utente reale (aprire pagine, cliccare, compilare campi, scorrere) mantenendo la sessione tra le chiamate, a differenza della sola lettura una tantum di `leggi_pagina_web`.

### Attività svolte
- ✅ **Nuovo modulo `tools/navigazione_web.py`**: `naviga_apri` (apre un URL e restituisce testo + elementi interattivi), `naviga_azione` (clicca, scrivi, premi, indietro/avanti, aggiorna, scorri), `naviga_stato` e `naviga_chiudi`; sessione Playwright persistente per conversazione, chiusa automaticamente dopo 10 minuti di inattività (`NAVIGA_TIMEOUT_INATTIVITA`), max 5 sessioni aperte in tutto (`NAVIGA_MAX_PAGINE`; dal 2026-12-15 il default è 3)
- ✅ **Sicurezza ereditata dal modulo web**: solo http/https, blocco IP privati e redirect verso reti interne (anti-SSRF), cookie accettati al primo caricamento
- ✅ **Test dedicati** (`tests/navigazione.py`, 24 controlli) su un piccolo sito web locale: apertura, click, compilazione campi, stato, chiusura
- ✅ **Lint**: corrette le 4 segnalazioni `ruff` sul nuovo codice (import non usati, import Playwright su righe separate, template JS senza `%` format, variabile inutilizzata) e formattati i file
- ✅ **Rinomina `test_navigazione.py` → `navigazione.py`**: a livello di modulo il file impostava variabili d'ambiente e importava il server; raccolto da pytest nella stessa sessione dei test e2e li rompeva (21 fallimenti). Ora si avvia da solo con `python tests/navigazione.py`, come `documenti.py`
- ✅ Test: **256/256 controlli superati** (prima degli annunci vocali), lint verde in CI

### Decisioni prese
- I file di test script-style non usano il prefisso `test_` per non essere raccolti da pytest; pytest esegue solo la suite e2e per area
- Il limite di elementi interattivi restituiti passa come argomento a `page.evaluate`, non più con la formattazione `%` del template JS

### Prossimi passi
- ⏳ Proxy vocale: leggere `meta.announcements` dalla lista dei tool e pronunciare una frase a caso (senza ripetizioni di fila) prima di ogni chiamata

---

## 2026-11-26 · Configurazione del server invisibile all'agente

### Problema
L'agente, dal terminale, riusciva a leggere variabili delle variabili fisse (`/etc/mcp-server/mcp-server.env`), per esempio quelle di GitHub. L'ambiente passato ai comandi toglieva solo le variabili con nomi "da segreto" (TOKEN, PASSWORD...), quindi `GITHUB_REPO_AUTORIZZATI`, `SMTP_USER`, `OPENWA_URL` e le altre arrivavano comunque. Inoltre, senza sandbox, un comando con lo stesso utente del server poteva leggere `/proc/<pid>/environ` del server, token compresi.

### Attività svolte
- ✅ **Ambiente dei comandi a elenco chiuso**: ai comandi dell'agente (terminale, Python, processi in background, conversioni, git) arrivano solo lingua, fuso, certificati e proxy; nessuna variabile di configurazione del server
- ✅ **Processo del server non ispezionabile** (`PR_SET_DUMPABLE=0`): `/proc/<pid>/environ` e la memoria del server non sono leggibili dai processi dello stesso utente, anche senza sandbox (verificato con due processi dello stesso utente: `Permission denied`)
- ✅ Test: nessuna variabile di configurazione nell'output di `env` del terminale, protezione attiva (**266/266 controlli superati**)

### Prossimi passi
- ⏳ Sul container: verificare che la sandbox sia attiva (`Terminale in sandbox` nel log) e valutare `TERMINAL_SANDBOX=obbligatoria`
- ⏳ Se l'agente ha visto il valore di `GITHUB_TOKEN`, revocarlo e crearne uno nuovo

---

## 2026-11-26 · Echo come unico canale per timer, sveglie e musica

### Contesto
L'agente gira su llama.cpp e si usa a voce tramite il bridge Alexa (oltre che in chat con OpenWebUI). Home Assistant non fa da intermediario: è solo uno dei sistemi che l'agente legge e comanda con i suoi strumenti.

### Attività svolte
- ✅ **Timer e sveglie solo sull'Echo**: tolte le notifiche tramite Home Assistant (notifica persistente, push, TTS, script) e il suono locale, con le variabili `TIMER_*`; senza bridge gli strumenti dei timer non vengono registrati
- ✅ **Musica solo sull'Echo**: tolti la riproduzione locale con mpv e i `media_player` di Home Assistant, con le variabili `MUSIC_DEFAULT_DEVICE`, `MUSIC_DEFAULT_VOLUME` e `MUSIC_MPV_*`; il parametro `dispositivo` diventa `echo`; senza bridge gli strumenti della musica non vengono registrati
- ✅ mpv non serve più (installazione, GitHub Actions, test); avviso nel log all'avvio se manca `ECHO_BRIDGE_URL`
- ✅ README riscritto per la nuova architettura; test riorganizzati (musica sull'Echo, controllo che senza bridge timer e musica siano disattivati): **264/264 controlli superati**

### Decisioni prese
- OpenWebUI resta in uso: domande con modulo interattivo, link ai file e immagini in markdown restano invariati

---

## 2026-11-25 · Integrazione con il bridge vocale Echo (ai-echo-dot-bridge)

### Obiettivo
Il proxy llama.cpp viene usato a voce tramite [ai-echo-dot-bridge](https://github.com/andreadegiovine/ai-echo-dot-bridge). Analizzate le richieste accettate dal bridge (`REQUESTS.md`) e adattati i servizi del server che devono parlare con l'Echo.

### Attività svolte
- ✅ **Client del bridge** `nucleo/echo_bridge.py`: richieste REST con token, errori del bridge mostrati in chiaro, elenco e ricerca degli Echo per nome, annunci con ripiego su notifica (anello giallo) quando l'Echo non parla ("non disturbare"), volume tramite lo strumento MCP `set_volume` del bridge
- ✅ **Timer e sveglie**: registrati anche sull'Echo (`/api/timers`, `/api/alarms`) per anello e suoneria nativi, annullamento propagato, Echo ricordato per i comandi successivi; nuove sveglie ricorrenti (`giorni`) e parametro `echo`; annuncio vocale alla scadenza per i timer che non è stato possibile registrare
- ✅ **Musica sull'Echo**: nuovo backend `BackendEcho` su `/api/music` con URL diretto, intestazioni HTTP di yt-dlp e titolo; la coda e la radio di brani simili restano del server (passaggio al brano successivo quando il bridge torna `idle`); dispositivo `echo` o nome dell'Echo, predefinito quando il bridge è configurato; volume e nuova azione `spegni_tra` (sleep del bridge, con dissolvenza; timer interno per gli altri dispositivi)
- ✅ **Processi lunghi**: `terminale_esegui(in_background=true, avvisa_al_termine=true)` annuncia sull'Echo la fine e l'esito
- ✅ `--check` elenca gli Echo trovati; firewall del container e documentazione aggiornati
- ✅ **Test**: bridge finto (REST + MCP) e nuova area `echo_bridge` (timer, sveglie, ricorrenti, ripiego, "non disturbare", musica, volume, spegnimento, avviso dei processi): **275/275 controlli superati**, 21 aree pytest

### Decisioni prese
- Campo `echo` vuoto di default: il bridge usa l'Echo dell'ultima richiesta vocale; il server memorizza il nome restituito
- Niente webhook in ingresso per gli eventi musicali: il server controlla lo stato ogni 2 secondi (come per gli altri dispositivi), così non serve aprire una rotta senza chiave API
- Le notifiche di Home Assistant dei timer restano attive accanto all'Echo

### Prossimi passi
- ⏳ Prova dal vivo con il bridge e un Echo vero (in particolare URL di YouTube e volume via MCP)
- 💡 Promemoria vocali (`/api/reminders`) e notifiche per gli eventi del calendario
- 💡 Webhook del bridge (`finished`, `error`) per un passaggio di brano più rapido

---

## 2026-11-25 · Revisione del codice: sicurezza, affidabilità, voce, qualità

### Attività svolte
- ✅ **Firewall del container** (proposta 1a): README con la configurazione del firewall di Proxmox che limita il container a internet più DNS, Home Assistant e OpenWA, e con la verifica; documentato il limite (server e agente condividono la rete del container)
- ✅ **Anti DNS rebinding**: le richieste dei tool web si collegano all'IP già verificato (header Host, SNI e certificato restano sul nome originale); trovato e corretto un difetto per cui con `NO_PROXY` impostato la protezione restava inattiva
- ✅ **Versioni bloccate**: `requirements.lock` (provato con la suite, installabile su Python 3.11, 3.12 e 3.13), usato da installazione e aggiornamento; solo yt-dlp sempre all'ultima versione
- ✅ **Nessun blocco del server**: letture, scritture e scansioni di file dei tool spostate in thread
- ✅ **Manutenzione automatica**: rotazione di `invii.log` e `hass_audit.log`, pulizia giornaliera di log dei processi, screenshot e cache dell'agente, spazio occupato nel log e in `--check`
- ✅ **Testi per la voce**: accenti veri al posto degli apostrofi (`è`, `più`, `già`...), niente emoji né punti elenco nei testi restituiti al modello
- ✅ **Qualità del codice**: nomi condivisi resi pubblici (`env_str`, `accetta_cookie`, `client_hass`...), `hass_esegui_servizio` divisa in funzioni, `ruff` per lint e formattazione (`pyproject.toml`)
- ✅ **Test**: pytest con un test per ogni area (20 aree), GitHub Actions su Python 3.11 e 3.12 con lint, formattazione e sandbox attiva (**255/255 controlli superati**)
- ✅ **Versione visibile**: commit in esecuzione nel log di avvio, in `/health` e in `--check`

### Decisioni prese
- La suite resta un'unica sequenza (gli scenari dipendono l'uno dall'altro); pytest la divide per aree invece che per file
- La versione si legge dai file di `.git` senza eseguire git, che rifiuterebbe un repository di proprietà di un altro utente

### Prossimi passi
- ⏳ **Chiave API obbligatoria per tutto il server** (proposta 2), da attivare al termine dello sviluppo
- ⏳ Verificare il primo esito di GitHub Actions e il firewall sul container reale
- 💡 Isolare la rete della sandbox dal resto del container (namespace di rete dedicato), così l'agente non raggiunge nemmeno Home Assistant e OpenWA

---

## 2026-11-24 · Ambienti di sviluppo per l'agente

### Problema
L'agente non riusciva a installare Node.js per eseguire dei test: nella sandbox non ha root (apt non funziona, ed è voluto) e la home era temporanea, quindi anche gli strumenti scaricati a mano andavano persi.

### Attività svolte
- ✅ Home persistente dell'agente: `DATA_DIR/home_agente`, vista come `/home/agente` nella sandbox, con `~/.local/bin`, `~/go/bin` e `~/.cargo/bin` nel PATH e `npm install -g` in `~/.local`; separata dal workspace ed esclusa dal controllo dei permessi all'avvio
- ✅ Nuovo strumento `ambiente_installa`: Node.js (con npm), Python tramite uv e Go dalle distribuzioni ufficiali, per architettura x86_64 e arm64
- ✅ Descrizione del terminale aggiornata: niente apt/sudo, come installare senza root
- ✅ 7 nuovi test con distribuzioni finte servite in locale (**252/252 superati**)

### Da verificare
- ⏳ Installazione reale da nodejs.org, go.dev e github.com (uv) sul server

---

## 2026-11-24 · Struttura a moduli, link ai file, GitHub

### Attività svolte
- ✅ **Codice diviso in moduli**: `mcp_server.py` (punto di ingresso, ~240 righe), `nucleo/` (configurazione, server e decoratore dei tool, utilità, rete, browser, workspace, sandbox, conferme degli invii, link ai file) e `tools/` con un file dal nome parlante per ogni gruppo di strumenti, ciascuno con le proprie costanti. Comportamento invariato: stessi 218 test superati prima delle novità
- ✅ **Immagini e file visibili nella chat**: il server pubblica i file del workspace su `/file/<token>/<nome>` con link firmati (HMAC) e a scadenza (`LINK_FILE_GIORNI`), senza chiave API. `screenshot_pagina`, `vedi_immagine` e `scarica_file` restituiscono il markdown con il link; nuovo strumento `link_file`; istruzioni al modello di non usare mai percorsi locali come link. L'indirizzo del server nei link è quello della richiesta del client, senza configurazione; `MCP_URL_PUBBLICO` è solo un'alternativa facoltativa
- ✅ **GitHub**: `github_clona`, `github_stato`, `github_commit`, `github_push`, `github_crea_pull_request`, solo sui repository in `GITHUB_REPO_AUTORIZZATI`. Token mai salvato su disco né visibile ai comandi dell'agente; commit nella sandbox; push e pull request con conferma obbligatoria e codice legato al commit; controllo della configurazione git prima del push (hook, proxy, fsmonitor, include, remote non autorizzati bloccano il push); niente push forzato
- ✅ 28 nuovi test, con repository GitHub finti (`file://`) e API simulate (**245/245 superati**)

### Decisioni prese
- Le parti condivise stanno in `nucleo/`, gli strumenti in `tools/`; per aggiungere uno strumento basta un modulo in `tools/` registrato in `tools/__init__.py`
- I link ai file sono capability firmate invece che protetti dalla chiave API, perché il browser non può inviarla con un tag `<img>`
- Il push usa il token solo dalla riga di comando del server, dopo aver verificato la configurazione del repository: l'agente non può usarlo per altro

- ✅ Servizio systemd: `/mnt` scrivibile (`ReadWritePaths=/mnt`) e non più nascosta (restano nascoste `/media` e `/srv`), così la cartella dei dati può stare su un disco montato lì; `DATA_DIR` si imposta nelle variabili fisse. README con la procedura per la cartella dei dati

### Da verificare
- ⏳ Link ai file visualizzati in OpenWebUI (il browser deve raggiungere l'indirizzo con cui OpenWebUI si collega al server)
- ⏳ Clone, push e pull request su GitHub reale con un token fine-grained

---

## 2026-11-21 · Sandbox del terminale

### Problema
Dal terminale l'agente ha trovato e potuto leggere file fuori dal workspace (`find / -name .env`: `/opt/mcp-server/.env`, `/mnt/hdd-esterno/...`). I tool sui file erano confinati, ma `terminale_esegui` ed `esegui_python` eseguivano comandi con i permessi dell'utente del servizio.

### Attività svolte
- ✅ Terminale, `esegui_python` e processi in background girano in una sandbox **bubblewrap**: vedono solo la cartella di lavoro (workspace o cartella della conversazione) e, in sola lettura, `/usr`, `/etc` (senza `/etc/mcp-server`) e il Python del server; `/tmp` e home temporanee; rete disponibile
- ✅ `TERMINAL_SANDBOX` = `auto` (predefinito) / `obbligatoria` / `disattivata`; all'avvio il log dice se la sandbox è attiva e, se no, perché
- ✅ Servizio systemd: `TemporaryFileSystem=/mnt:ro /media:ro /srv:ro`, che nasconde i dischi montati all'intero server anche senza sandbox
- ✅ `bubblewrap` tra i pacchetti di installazione; README (sezione Sicurezza riscritta) e problemi comuni aggiornati
- ✅ 9 nuovi test: niente `/opt`, `/mnt` né file fuori dal workspace, scritture solo nella cartella di lavoro, rete, Python, modalità obbligatoria e auto (**218/218 superati**)

### Da verificare
- ⏳ bubblewrap nel container LXC di Proxmox come utente `mcp` (potrebbe richiedere la funzionalità Nesting)
- ⏳ `TemporaryFileSystem=` nel servizio sul container reale

---

## 2026-11-20 · Lettura dei documenti

### Attività svolte
- ✅ `file_leggi` estrae il testo dai documenti del workspace: PDF (anche protetti senza password o scansionati, con OCR), Word `.docx`/`.doc`, Excel `.xlsx`/`.xls`, PowerPoint `.pptx`/`.ppt`, LibreOffice `.odt`/`.ods`/`.odp`, RTF, EPUB, email `.eml`, immagini (OCR) e archivi zip/tar (elenco dei file); paginazione con `da_riga`/`num_righe`, cache del testo estratto
- ✅ Dipendenze Python aggiunte: `python-docx`, `openpyxl`, `xlrd`, `python-pptx`, `striprtf`, `pypdfium2`. Facoltativi sul sistema: `tesseract-ocr` (+ `tesseract-ocr-ita`) per l'OCR, LibreOffice `-nogui` per i vecchi formati Office e per gli `.xls` che in realtà sono HTML; se mancano, lo strumento indica il comando `apt`
- ✅ Nuove variabili `OCR_LINGUE` e `OCR_MAX_PAGINE`
- ✅ 26 nuovi test con documenti generati al momento, anche convertiti con LibreOffice e riconosciuti con l'OCR (**209/209 superati**)

### Decisioni prese
- HTML, CSV, JSON e codice restano testo grezzo, per poterli modificare con `file_modifica`
- LibreOffice viene usato solo per i formati binari vecchi, una conversione alla volta e con un profilo dedicato in `data/.libreoffice`

### Da verificare
- ⏳ LibreOffice e tesseract eseguiti dal servizio come utente `mcp` con `ProtectSystem=strict` (provati solo come root nei test)

---

## 2026-11-19 · Cartelle per conversazione

### Attività svolte
- ✅ **Variabili fisse fuori dal repository**: segreti e valori personali in `/etc/mcp-server/mcp-server.env` (permessi 600), caricati direttamente dal servizio con `EnvironmentFile=-/etc/mcp-server/mcp-server.env` (facoltativo, ha la precedenza sul `.env`); inizialmente tramite un drop-in di systemd, poi reso il modo standard della repo. Il `.env` diventa una copia di `.env.example`, sostituita a ogni aggiornamento; nessuna modifica al codice
- ✅ `.env.example`: segnaposto di segreti e preferenze commentati (`MCP_API_KEY`, `HASS_TOKEN`, `HASS_URL`, `METEO_DEFAULT_LOCALITA`, `MUSIC_DEFAULT_DEVICE`), perché copiati nel `.env` diventerebbero valori attivi
- ✅ README: sezione "Variabili fisse" (file, caricamento, verifica) e comando di aggiornamento completo che copia anche `.env.example` e il servizio
- ✅ Tutti gli strumenti che usano il workspace accettano `id_conversazione` (facoltativo): lavorano in `data/workspace/<id>/`, creata se non esiste. Riguarda terminale, processi in background, Python, `file_*`, download, screenshot, `vedi_immagine` e allegati locali di email e WhatsApp
- ✅ Confinamento nella cartella della conversazione, validazione dell'ID, `$WORKSPACE` del terminale puntato sulla cartella, lista dei processi filtrata per conversazione, log alla creazione di ogni cartella (**183/183 superati**)
- ✅ Provata e poi rimossa, su richiesta, la lettura automatica dell'ID dall'header `X-OpenWebUI-Chat-Id`

### Decisioni prese
- L'ID arriva solo dal parametro `id_conversazione`, passato dal modello; senza ID gli strumenti lavorano nella radice del workspace come prima

---

## 2026-11-18 · Titoli adatti alla voce, guida all'aggiornamento, domande all'utente

### Attività svolte
- ✅ Titoli dei tool resi leggibili da un sintetizzatore vocale: tolti parentesi, due punti e prefissi tecnici (OpenWebUI li mostra in chat come `Uso "<titolo>"...`). Esempi:
  - `Terminale (bash)` → `Terminale`
  - `Home Assistant: cerca entità` → `Cerca dispositivi della casa`
  - `Google Calendar: crea evento` → `Crea evento nel calendario`
- ✅ Nuovo test che controlla che ogni titolo contenga solo lettere e spazi (**124/124 superati**)
- ✅ README: nuova sezione **Aggiornamento** (git pull, dipendenze, browser Playwright, confronto delle variabili del `.env`, riavvio del servizio, ritorno alla versione precedente)

- ✅ Nuovo strumento `chiedi_all_utente`: domande con opzioni prefissate (anche a scelta multipla) e/o risposta libera
  - Modalità predefinita "domanda in chat": il modello pone la domanda in modo naturale e senza simboli (adatta alla voce) e attende la risposta; funziona con qualsiasi client
  - Modulo interattivo (elicitation MCP, `ENABLE_ELICITATION`, attivo di default), con ripiego automatico sulla domanda in chat se il client non la supporta
  - Filtrato dal log un errore innocuo che la libreria MCP registra alla chiusura delle sessioni
  - 15 nuovi test, tra cui un client MCP che compila il modulo e un server con `ENABLE_ELICITATION=false`; tutta la suite gira ora in modalità con sessione (**139/139 superati**)

- ✅ Primo collaudo con OpenWebUI: la modalità con sessione funziona; OpenWebUI non mostra i moduli interattivi, quindi le domande passano da sole alla chat
- ✅ Domande in chat più adatte ai modelli locali: il server prepara la frase già pronta da dire (es. "Scegli un numero da 1 a 5: 1, 2, 3, 4 oppure 5?"), istruzioni più brevi, niente elenco ridondante "1. 1"; regola "rispondi sempre in italiano" anche nelle istruzioni del server (il modello aveva inserito parole in cinese); log che indica quando la domanda passa in chat (**141/141 superati**)

- ✅ **Rubrica, email e WhatsApp**
  - `rubrica_salva` / `rubrica_cerca` / `rubrica_elimina`: contatti con email e numero; `io` indica l'utente; numeri normalizzati (prefisso `39` predefinito)
  - `invia_email` (SMTP, allegati da URL o workspace) e `invia_whatsapp` (WAHA self-hosted o CallMeBot)
  - Flusso: recapito mancante → il modello chiede "A quale indirizzo email te la mando?" e lo salva in rubrica; recapito presente → "Mando la mail a ...?"; invio solo dopo la conferma, con codice monouso che blocca destinatario e contenuto
  - Conferma con modulo interattivo quando il client lo supporta; registro degli invii in `data/invii.log`
  - 23 nuovi test con SMTP, WAHA e CallMeBot simulati (**164/164 superati**)

- ✅ **Gateway WhatsApp OpenWA** (open source MIT, self-hosted, gratuito senza funzioni a pagamento) aggiunto come opzione consigliata; endpoint `send-text` / `send-image` per sessione, immagini in base64, errori chiari per sessione o chiave sbagliate (**167/167 superati**)

- ✅ **Rimossi i gateway WAHA e CallMeBot**: WhatsApp passa solo da OpenWA; non serve piu' `WHATSAPP_BACKEND`, lo strumento si attiva con `OPENWA_URL` e `OPENWA_SESSION_ID` (**164/164 superati**)

- ✅ **Correzioni dopo il primo uso reale**
  - Messaggio chiaro, con il comando da eseguire, quando Playwright viene aggiornato ma il suo Chromium non è installato (`Executable doesn't exist`)
  - Le cartelle dati si creano solo all'avvio del servizio, non con `--check`: eseguito come root, creava un workspace di proprietà di root, non scrivibile dall'utente `mcp` (`PermissionError`)
  - All'avvio il server segnala nel log i file di `data/` non scrivibili e il comando `chown` per sistemarli; gli errori di permesso nei tool hanno un messaggio comprensibile
  - README: due nuove voci nei problemi comuni (**167/167 superati**)

### Decisioni prese
- Email via SMTP (universale; con Gmail basta una password per le app) invece delle API Gmail
- OpenWA preferito a WAHA: licenza MIT, nessuna funzione a pagamento, progetto molto diffuso. Il suo server MCP non viene collegato direttamente a OpenWebUI, per mantenere rubrica e conferma obbligatoria
- WhatsApp solo tramite OpenWA (WAHA e CallMeBot valutati e poi rimossi): qualsiasi numero e immagini, ma non ufficiale, con rischio di blocco del numero. Le API ufficiali Meta sono escluse per complessità (account business, modelli di messaggio)
- La conferma obbligatoria usa un codice monouso legato al messaggio preparato: il modello non puo' cambiare destinatario o contenuto dopo la conferma
- L'elicitation funziona solo con server con sessione e risposte in streaming (verificato: con `stateless_http` + `json_response` la richiesta al client non arriva)
- `ENABLE_ELICITATION` **attiva di default**: se il client non supporta i moduli, le domande tornano testuali da sole. Il cambio di trasporto (sessione + streaming) non è ancora stato provato con OpenWebUI; in caso di problemi `ENABLE_ELICITATION=false` ripristina la modalità originale
- I titoli sono frasi naturali in italiano, pensate per l'integrazione futura con un servizio vocale; i nomi tecnici dei tool (`hass_cerca_entita`, ...) non cambiano, quindi le configurazioni esistenti restano valide

---

## 2026-11-17 · v2.0: riscrittura completa del server

### Punto di partenza
Server MCP v1 con 6 tool: data/ora, ricerca Google con Playwright, lettura pagine, meteo per coordinate, calcolatrice, lettura stati di Home Assistant (con token scritto nel codice e dump di tutte le entità).

### Attività svolte
- ✅ **Base del server**
  - Tutti i tool resi asincroni (le chiamate bloccanti girano in thread), così le richieste non si bloccano a vicenda
  - Decoratore `tool()` comune: gestione uniforme degli errori, messaggi leggibili per il modello, gruppi di tool attivabili e disattivabili, `DISABLED_TOOLS`
  - Configurazione da variabili d'ambiente e file `.env`, nessun segreto nel codice
  - Autenticazione opzionale `MCP_API_KEY` (Bearer o `X-API-Key`), endpoint `/health`
  - Ciclo di vita: ripristino dei timer e avvio del monitor musicale all'avvio; chiusura di browser, mpv e processi allo spegnimento
  - Opzione `--check` per vedere quali gruppi e tool sono attivi
- ✅ **Servizi esistenti migliorati**
  - Ricerca: Google, poi DuckDuckGo, poi Bing; filtro di annunci e duplicati; decodifica dei redirect di Google e Bing
  - Lettura pagine: supporto PDF, estrazione in markdown, divisione in parti, immagini principali, cache di 10 minuti
  - Browser: sessione persistente con cookie salvati, pagine in parallelo, riavvio automatico dopo un crash, gestione dei banner cookie
  - Meteo: geocodifica per nome della località, previsioni fino a 16 giorni, descrizioni in italiano
  - Calcolatrice: funzioni, costanti, percentuali, protezione da espressioni troppo costose
  - Data e ora: giorno della settimana, numero di settimana, fuso orario opzionale
- ✅ **Home Assistant affidabile e sicuro**
  - Client con retry, timeout, messaggi d'errore chiari, cache breve
  - `hass_cerca_entita` con sinonimi italiani, aree e tolleranza agli errori di battitura (al posto del dump completo)
  - `hass_stato` in tempo reale, `hass_panoramica`, `hass_storico` (statistiche), `hass_servizi`
  - `hass_esegui_servizio` con allowlist di domini, blocco di restart/stop/reload, validazione degli entity_id, rifiuto di `all` e `area_id`, conferma obbligatoria per serrature, allarmi, garage e cancelli, blocklist e allowlist di entità, sola lettura, audit log
  - Attributi sensibili (token, password) nascosti
- ✅ **Immagini:** `cerca_immagini` con anteprime visibili al modello e markdown per la chat, `vedi_immagine`, `screenshot_pagina`
- ✅ **Terminale e workspace:** `terminale_esegui` (con processi in background), `terminale_processi`, `esegui_python`, `file_leggi`, `file_scrivi`, `file_modifica`, `file_elenca`, `file_cerca`, `scarica_file`; confinamento dei percorsi e rimozione dei segreti dall'ambiente dei comandi
- ✅ **Musica stile Alexa:** ricerca su YouTube Music e radio di brani simili; riproduzione in locale (mpv via IPC) o su un media_player di HA; passaggio automatico al brano successivo; controlli e coda
- ✅ **Timer e sveglie:** multipli, con etichetta, persistenti al riavvio, notifiche tramite HA (persistent notification, push, TTS, script) e suono locale
- ✅ **Google Calendar:** elenco, creazione, modifica ed eliminazione (con conferma) di eventi e lista dei calendari; autenticazione con service account o OAuth (`--google-auth`)
- ✅ **Altri strumenti:** `cerca_notizie` (Google News RSS), `converti_valuta` (BCE), memoria permanente
- ✅ **Sicurezza web:** protezione anti-SSRF (niente rete locale, niente `file://`, controllo su ogni redirect e su ogni richiesta del browser), limiti di dimensione
- ✅ **Test:** suite end-to-end con un client MCP reale, un Home Assistant finto e un sito finto (**123/123 superati**)
- ✅ **Deploy e documentazione:** guida per Proxmox LXC + venv, gestione del `.env`, servizio systemd con hardening (utente `mcp`, `EnvironmentFile`, `ProtectSystem=strict`), analisi del confinamento dell'agente, README

### Decisioni prese
- Endpoint sulla root `/` con `stateless_http` e `json_response`, per compatibilità con OpenWebUI (dal 2026-11-18 solo con `ENABLE_ELICITATION=false`)
- Dipendenza fissata a `mcp<2`: la versione 2.x rinomina FastMCP in MCPServer
- Il confine di sicurezza del terminale è affidato al sistema operativo (container unprivileged, utente dedicato, systemd, firewall), non al codice
- Il calendario usa il service account come metodo principale, adatto a un server senza interfaccia grafica

### Non verificato (rete esterna non disponibile durante lo sviluppo)
- ⏳ Ricerca su Google e Bing reali (parser provati solo su HTML di esempio)
- ⏳ YouTube e YouTube Music reali (ricerca, radio, estrazione degli stream)
- ⏳ Google Calendar reale
- ⏳ Servizio systemd con hardening su un container vero (in particolare Chromium con `ProtectSystem=strict` e utente `mcp`)

---

## Prossimi passi

- ⏳ Primo deploy su Proxmox e verifica dal vivo di ricerca, musica e calendario
- ⏳ Collaudo con OpenWebUI: visualizzazione delle immagini restituite dai tool e scelta dei tool da tenere attivi per il modello in uso
- ⏳ Provare l'invio reale di email (Gmail) e WhatsApp (OpenWA)
- ⏳ Verificare con OpenWebUI la modalità con sessione (default) e se mostra i moduli interattivi; in caso di problemi usare `ENABLE_ELICITATION=false`
- ✅ Sandbox dei comandi del terminale con bubblewrap (fatto il 2026-11-21)
- ✅ Esecuzione dei test in GitHub Actions (fatto il 2026-11-25)
- ✅ Integrazione con un servizio vocale: testi dei tool senza emoji (2026-11-25) e bridge Echo (2026-11-25/26)
