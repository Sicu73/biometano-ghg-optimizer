# PR 9 — preparazione migrazione tenant (non deploy)

**Non eseguire su produzione senza approvazione e finestra di manutenzione.**
L'helper non determina la proprietà dei dati. Non inferisce il proprietario da
nomi come `default`, non tocca account, impostazioni, credenziali o database di
origine, non migra namespace demo/preesistenti. È stato provato su SQLite sintetici.

## Prerequisiti e dry run

1. Individuare ambiente effettivo, versione, percorso e persistenza delle due basi (`users.db`, `metaniq_daily.db`); nessun dato è stato letto dal servizio reale. Streamlit Community Cloud con filesystem volatile non è una persistenza professionale affidabile. Predisporre storage durevole, backup e ripristino provati prima di usare dati aziendali. Non cambiare configurazioni senza approvazione.
2. Fermare tutti gli scrittori (app e webhook) durante la copia; fare checkpoint WAL tramite procedura controllata, verificare assenza di `-wal`, `-shm`, `-journal`. Conservare copia immutabile e verificata di entrambi i database, commit e configurazione sicura (mai includere segreti nel report). Il helper rifiuta i sidecar, ma non può dimostrare autonomamente che tutti i processi siano fermi.
3. L'operatore documenta la proprietà di **ogni** impianto legacy, compila un JSON con `legacy_plant`, `tenant_id` esatto UUID attivo, `target_plant` (esempio fittizio sotto). Namespace demo e tenant disattivi/sconosciuti restano in quarantena logica, non vengono assegnati automaticamente. Collisioni, schema non riconosciuto, metadati mancanti, periodi incoerenti e mapping incompleto bloccano l'esecuzione.
4. In ambiente di preparazione, usare snapshot e mapping approvato. Comandi illustrativi, non istruzione di esecuzione su produzione:

```json
[{"legacy_plant":"legacy-A","tenant_id":"b89b6f5c-bf48-4a2d-b2ec-d6ab44c3f56a","target_plant":"plant-A"}]
```

```sh
python scripts/migrate_legacy_tenants.py --source daily-snapshot.db --users users-snapshot.db --mapping approved-mapping.json
```

Il dry run non crea output e restituisce hash degli input, mapping e hash del piano, conteggi, numero di namespace demo, tenant sconosciuti/inattivi e legacy non mappati. Conservare il report **privatamente**, poiché contiene identificativi aziendali. Approvare il report e l'hash prima di creare una copia:

```sh
python scripts/migrate_legacy_tenants.py --source daily-snapshot.db --users users-snapshot.db --mapping approved-mapping.json --execute-copy --output migrated-new.db --plan-sha256 <hash-approvato>
```

L'output deve essere nuovo. La migrazione cambia solo `plant_id` nelle tre tabelle in una transazione; confronta conteggi e hash payload (inclusi zero/NULL e metadati), integrity e FK. Lo schema storico non viene alterato; le colonne REMI/note/versione nuove vengono inizializzate **solo su una copia operativa candidata**, non sui due snapshot. Eventuali schema parziali o dati non rappresentabili richiedono revisione. L'helper non migra users.db e non tocca Stripe.

## Prova di integrazione e blocchi di rilascio

- Su copia separata users: controllare schema completo e applicare `auth.init_db()` per `session_version`, verificando preservazione password hash, tenant, piani e identificativi Stripe. Candidate aggiunge solo quella colonna, non sana altre colonne mancanti. Configurare auth reale con segreto casuale valido e librerie `bcrypt`, `PyJWT`, Stripe solo se autorizzato; demo esplicita solo ambiente dimostrativo separato. Non riutilizzare placeholder. Obbligare nuovo login (JWT vecchi senza `sv` respinti). Provare login valido/errato, token scaduto, revoca password, utente disattivato, ruoli e isolamento simultaneo tra due tenant (lettura, modifica, salvataggio, export, cancellazione).
- Verificare che ogni record mappato sia visibile solo al proprietario; record demo/ignoti non devono diventare visibili. Comparare ore, REMI, quantità, date, note e report; provare salvataggio concorrente. Il nuovo `save_month` resta overwrite del mese; la gestione di aggiornamenti simultanei richiede un controllo versione/lock applicativo da validare.
- Stripe: staging con ambiente test autorizzato o mock, nessuna chiamata reale non autorizzata. Riconciliare eventi, prezzi e stato abbonamenti reali con operatore; verificare retry/idempotenza e cancellazione. Valutare revoca dei singoli token al logout, policy past_due, eventuali privilegi storici e trattamento eliminazioni account. Non dichiarare la conformità GDPR o la sicurezza commerciale dal solo test unitario.
- Nessun deploy automatico: l'operatore approva mappatura, storage, configurazione, risultati di prova, procedura di cutover e rollback. La UI è un simulatore gestionale, non certificazione normativa.

## Rollback

La baseline precedente è **fail-open** e non isola i record legacy in demo; non riaprirla al pubblico nemmeno per fare rollback. Ripristinare anzitutto il servizio in manutenzione/chiuso. Conservare la nuova coppia DB con hash, backup e coda eventi Stripe; nessuna sovrascrittura dei backup. Il rollback può usare snapshot originali solo se nessuna nuova scrittura è avvenuta oppure previa riconciliazione verificata delle modifiche dopo il cutover. Conservare i record nuovo namespace per eventuale recupero; non trasformarli automaticamente in legacy. Ripristinare in ambiente protetto, azzerare sessioni e ruotare il segreto se necessario; prima della riapertura provare di nuovo isolamento e autorizzazioni. Documentare esito e rollback e richiedere approvazione per il rilascio reale.
