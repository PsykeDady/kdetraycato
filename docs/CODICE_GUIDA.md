# Guida al codice

Questa guida serve per modificare il progetto senza dover capire tutto in una
volta. Il codice e' diviso per responsabilita': quando vuoi cambiare un
comportamento, cerca prima il file giusto e poi segui il flusso descritto qui.

## Mappa veloce

- `src/cato_kde_connector/__main__.py`: punto di ingresso. Legge gli argomenti,
  carica la configurazione, prepara il log e avvia la GUI oppure la modalita'
  da terminale.
- `src/cato_kde_connector/app.py`: collega tutti i pezzi. Riceve i segnali del
  tray, chiama il monitor e decide quando mostrare notifiche.
- `src/cato_kde_connector/tray.py`: crea icona, menu e click del tray. Non
  esegue comandi: emette solo segnali come `connectRequested`.
- `src/cato_kde_connector/dialogs.py`: finestre grafiche per stato,
  impostazioni e richiesta username.
- `src/cato_kde_connector/monitor.py`: thread di lavoro. Tiene una coda di job
  e garantisce che i comandi verso Cato partano uno alla volta.
- `src/cato_kde_connector/cato.py`: esegue davvero `cato-sdp` e `systemctl`.
  Qui ci sono timeout, kill del processo bloccato, recovery e retry.
- `src/cato_kde_connector/parser.py`: interpreta il testo restituito da
  `cato-sdp status` e lo trasforma in stati interni come `CONNECTED` o
  `SESSION_EXPIRED`.
- `src/cato_kde_connector/config.py`: carica, valida e salva
  `~/.config/cato-kde-connector/config.json`.
- `src/cato_kde_connector/notifications.py`: invia notifiche tramite
  `notify-send` oppure tramite il tray.
- `src/cato_kde_connector/icons.py`: genera le icone colorate in base allo
  stato della VPN.

## Flusso di avvio

1. `run.sh` imposta `PYTHONPATH=src` e lancia `python3 -m cato_kde_connector`.
2. `__main__.py` legge gli argomenti (`--status`, `--selftest`, ecc.).
3. `Config.load()` legge il JSON di configurazione. Se manca, usa i default.
4. `setup_logging()` prepara il file di log.
5. Se non sei in modalita' CLI, `_acquire_lock()` impedisce una seconda istanza.
6. `build_application()` crea la `QApplication`.
7. `CatoTrayApplication` crea tray, notifiche e monitor.
8. `monitor.start()` avvia il thread di lavoro.
9. Il worker fa subito un primo `cato-sdp status`.

## Quando premi Connect

1. Il tray emette `connectRequested`.
2. `app.py` riceve il segnale in `on_connect()`.
3. Se non c'e' uno username configurato, apre il prompt e poi salva la config.
4. `app.py` chiama `monitor.connect_vpn(username)`.
5. `monitor.py` mette in coda un job `connect`.
6. Il worker prende il job e chiama `CatoClient.connect()`.
7. `cato.py` esegue `cato-sdp start --user <username>`.
8. Se il comando si blocca, viene ucciso il process group e puo' partire la
   recovery con restart del servizio.
9. Dopo il connect, il worker fa un nuovo `status` per conoscere lo stato reale.
10. `app.py` riceve lo snapshot, aggiorna tray/finestra e valuta le notifiche.

### Connect con tunnel non autenticato (UNAUTH)

Prima dello `start`, `connect()` fa uno `status` di controllo. Se serve
un'autenticazione, segue questa scala:

1. **LINK-START**: lo `status` contiene il link SSO → lo si apre, niente `start`.
2. **STOP-START** (`_stop_start_for_auth_link`): nessun link → `cato-sdp stop` e
   poi `start --user`. Se l'output dello `start` ha il link, lo si apre. Non
   serve root e ci vogliono pochi secondi.
3. **RESET-START** (`_recover_missing_auth_link`): lo `stop` va in timeout, oppure
   lo `start` non dà il link → `systemctl restart`, poi `status` e, se il tunnel
   è giù, un nuovo `start`.

Perché serve STOP-START: il daemon emette il link una volta sola
(`requestExternalBrowser` nel suo log) e lo `status` lo mostra solo per una
decina di secondi. Se nessuno lo apre (per esempio di notte), il daemon resta
in `CONNECTED_UNAUTH_IN_BROWSER` per ore: lo `status` dice solo
`STATE_CONNECTED_UNAUTH` e ogni `start` risponde "Authentication is already in
progress", ma nel browser non c'è niente. Lo `stop` lo sblocca.

L'ultimo link visto viene comunque conservato (`_remember_auth_url`) e offerto
nel menu come "Copy last authentication link (may be expired)".

## Quando premi Disconnect

1. Il tray emette `disconnectRequested`.
2. `app.py` segna `_expected_disconnect = True`, cosi' la disconnessione non
   viene notificata come caduta inattesa.
3. `monitor.py` mette in coda un job `disconnect`.
4. `cato.py` esegue `cato-sdp stop`.
5. Il worker fa un nuovo `status`.
6. Se lo stato diventa `DISCONNECTED`, `app.py` mostra una notifica normale.

## Quando premi Restart Client

La voce di menu non viene mai disabilitata: serve proprio quando il client e'
bloccato e tutto il resto e' grigio. Per questo il job scavalca la coda.

1. Il tray emette `restartRequested`.
2. `monitor.py` mette in coda un job `restart`, alza `_restart_requested` e
   chiama `CatoClient.abort_current()`.
3. `abort_current()` uccide il process group del comando in corso. Il suo
   risultato viene marcato `aborted` e scartato: non e' un errore del client,
   quindi non genera notifiche e non fa partire la recovery.
4. I job rimasti in coda (un connect o un disconnect gia' cliccati) vengono
   scartati: farli partire ritarderebbe solo il restart.
5. `cato.py` sceglie l'helper privilegiato:
   `sudo -n`, `pkexec`, nessuno se sei root, oppure la modalita' `auto`.
6. Esegue `systemctl restart cato-client`. Questo comando non e' interrompibile:
   fermare `systemd` a meta' lascerebbe l'unit in uno stato ignoto.
7. Aspetta `recovery_wait` secondi.
8. Esegue `status` per aggiornare la GUI e azzera `_restart_requested`.

## Quando il tunnel cade da solo

Dopo una lettura `CONNECTED` seguita da `DISCONNECTED`, `app.py` programma un
reconnect automatico (`_schedule_auto_reconnect`) dopo `auto_reconnect_delay`
secondi.

Il punto delicato e' *quando non farlo*: `cato-sdp start` apre il browser per
l'SSO, e se nessuno e' davanti al PC resta appeso fino al timeout, dopodiche' la
recovery riavvia il servizio senza motivo. `_block_auto_reconnect()` spegne
quindi il meccanismo fino al successivo connect manuale quando:

- lo stato passa per `SESSION_EXPIRED` o `AUTH_REQUIRED`;
- lo snapshot di `DISCONNECTED` porta gia' un `auth_url` (stessa situazione,
  vista senza il polling intermedio);
- un tentativo automatico e' appena fallito (mai due di fila).

`_unblock_auto_reconnect()` lo riaccende su `on_connect()` e quando il tunnel
torna `CONNECTED`. L'interruttore generale e' la chiave `auto_reconnect`
(spunta "Reconnect after an unexpected drop" nelle impostazioni), **disattivata
di default**: se la togli, anche un reconnect gia' programmato viene annullato.

## Come funziona la recovery

La recovery parte quando un comando va in timeout oppure quando l'output indica
che il daemon non risponde.

1. `_run_with_recovery()` esegue il comando.
2. `_needs_recovery()` decide se il problema e' recuperabile.
3. `restart_service()` riavvia `cato-client`.
4. Dopo `recovery_wait`, il comando originale viene ritentato.
5. `max_retries` decide quante volte riprovare.

I comandi mancanti o non eseguibili (`rc` 126/127) non fanno partire recovery:
riavviare il servizio non risolverebbe un binario assente.

## Come funziona il parser

Tutto il testo di `cato-sdp status` deve essere interpretato solo in
`parser.py`.

- `STATE_MAP` contiene i token esatti, per esempio `STATE_AUTHENTICATED`.
- `STATE_KEYWORDS` gestisce token nuovi ma simili, per esempio un futuro
  `STATE_REAUTHENTICATING`.
- `TEXT_PATTERNS` gestisce messaggi senza token, errori e sessioni scadute.
- `_extract_fields()` legge campi come user, account, PoP, tunnel IP e URL.

Se una nuova versione di Cato cambia le frasi dello status, quasi sempre devi
modificare solo `STATE_MAP`, `STATE_KEYWORDS` o `TEXT_PATTERNS`.

## Modifiche comuni

### Aggiungere una voce al menu tray

1. In `tray.py`, aggiungi un nuovo `Signal`.
2. In `_build_menu()`, crea una `QAction` e collegala al signal.
3. In `app.py`, collega il signal a un metodo dentro `_connect_signals()`.
4. Nel nuovo metodo di `app.py`, chiama `monitor` se serve eseguire un comando.

### Cambiare ogni quanto viene controllato lo stato

Il valore e' `poll_interval` in `config.py`. L'utente puo' modificarlo dalle
impostazioni. Il worker lo usa in `monitor.py` per calcolare il prossimo poll.

### Aggiungere una nuova impostazione

1. Aggiungi un campo nella dataclass `Config`.
2. Aggiungi il valore in `config/config.example.json`.
3. Se serve, aggiungi validazione in `Config.sanitize()`.
4. Se deve essere modificabile da GUI, aggiungi il widget in `SettingsDialog`.
5. Aggiungi il valore restituito da `SettingsDialog.values()`.

### Cambiare una notifica

Le transizioni principali sono in `app.py`, metodo `_handle_transition()`.
L'invio effettivo e' in `notifications.py`.

### Cambiare un comando Cato

I comandi stanno in `cato.py`. Le funzioni principali sono:

- `status()` -> `cato-sdp status`
- `connect()` -> `cato-sdp start`
- `disconnect()` -> `cato-sdp stop`
- `restart_service()` -> `systemctl restart cato-client`

Non chiamare questi comandi dalla GUI: devono restare nel worker di
`monitor.py`, altrimenti il tray puo' bloccarsi.

## Regole pratiche per non rompere il progetto

- Se devi interpretare testo di Cato, lavora in `parser.py`.
- Se devi eseguire un comando esterno, lavora in `cato.py` e fallo passare dal
  worker.
- Se devi cambiare bottoni, menu o finestre, lavora in `tray.py` o `dialogs.py`.
- Se devi reagire a un cambio di stato, lavora in `app.py`.
- Dopo una modifica, almeno esegui:

```bash
python3 -m compileall -q src
PYTHONPATH=src ./run.sh --status
```

Il secondo comando richiede il client Cato installato; se non c'e', serve solo
per vedere che l'errore venga gestito correttamente.
