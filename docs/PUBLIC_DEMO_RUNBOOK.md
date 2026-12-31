# Rilascio della demo pubblica isolata

La demo è destinata a dati fittizi, non ai registri aziendali. Il comportamento senza profilo rimane **fail-closed**. La versione canonica di questo repository contiene un profilo non segreto, `.streamlit/public_demo_profile.json`, con il valore JSON esatto `{"public_demo":true}`, approvato esclusivamente per la demo pubblica isolata. Verificare repository, branch, entrypoint e isolamento dell'ambiente prima della distribuzione.

## Configurazione della sola app dimostrativa

In un ambiente dedicato senza database produttivi montati, il profilo esplicito abilita la demo quando la configurazione Secrets Streamlit è leggibile e `auth.demo_mode` è assente. Alternativamente, il gestore può specificare nei Secrets (non committare file di segreti):

```toml
[auth]
demo_mode = true
```

Per un ambiente privato/autenticato il gestore deve impostare **esplicitamente** `[auth] demo_mode = false`: prevale sul profilo pubblico. Un valore non booleano, una sezione `auth` malformata, un errore nel leggere i Secrets oppure un profilo assente/non valido non abilitano la demo; non sono ammessi fallback impliciti. Se il gestore non può verificare i Secrets del deployment, non rimuovere o sovrascrivere valori esistenti. Il profilo repository non contiene credenziali.

Non inserire credenziali Stripe, chiavi o connessioni a sistemi produttivi nella demo. Mantenere `runner.enforceSerializableSessionState` al valore predefinito `false`: la sessione mantiene una connessione SQLite in memoria, non serializzabile. Non attivare telemetria o recapiti esterni per il profilo demo. In demo la logica applicativa non usa database persistenti di registro, analytics o lead e chiede esclusivamente dati fittizi nel gate download; i dati si perdono quando termina la sessione. Una nuova sessione ha un database separato. Non importare dati aziendali o attivare un account reale in questo ambiente.

## Prima del passaggio

1. Confermare in console Streamlit che l'istanza pubblica punti alla repo e al branch corretti. Conservare il riferimento al commit attuale. Non cancellare o riallocare eventuali registri esistenti; l'isolamento demo non li rende visibili.
2. Verificare che CI e test locali sul commit candidato siano verdi. Il collaudo isolato finale ha superato 642 test e ha verificato in Chrome reale desktop e mobile (390 px) le quattro schede, l'indicatore non valutabile senza dati e il download PDF. Due contesti browser separati non condividono il gate di download; nessun database persistente creato nella prova.
3. Configurare il profilo esplicito solo per l'istanza pubblica autorizzata. Se la console non è accessibile o il deployment non è verificabile, non effettuare merge automatici.
4. Dopo l'aggiornamento testare l'URL pubblico: caricamento, assenza di errori, banner demo, riga vuota non valutabile, operatività delle schede, export e isolamento tra due sessioni. Non inserire dati reali.
5. In caso di problemi, mantenere il servizio chiuso o in manutenzione, ripristinare il candidato verificato precedente in ambiente isolato. Non ripubblicare una baseline priva dei nuovi controlli di isolamento. Ripetere i test prima di riaprire.

Per l'eventuale applicazione con account reali e dati permanenti, usare il profilo autenticato separato e seguire `TENANT_MIGRATION_RUNBOOK.md`. Non costituisce attestazione di conformità GSE/RED.
