## b-lance 1.9.6 (versionCode 49)

Aggiornamento in-place dalla 1.9.5: stessa chiave di firma, nessuna
disinstallazione necessaria.

### App

- **Token di sessione cifrato** nell'archivio protetto di Android (Keystore),
  con migrazione automatica da quello vecchio: niente più segreto in chiaro.
- **Backup di sistema disattivato** per i dati dell'app: token e gruppi del
  Cassiere non finiscono in un backup cloud.
- **Ripristino** di spese e pagamenti annullati per errore, come sul sito.
- **Schermata Amici**: codice personale copiabile, richieste in arrivo da
  accettare, in uscita in attesa, rimozione, aggiunta via @username o codice.
- **Coda offline più solida**: una modifica rifiutata dal server non blocca più
  tutte le successive; una sessione scaduta riporta al login una volta sola.
- **CSV del gruppo** nello stesso formato dell'export del sito.
- Errori di rete nel salvataggio dei wallet ora mostrati invece di bloccare il
  foglio.

### Web

- Recupero password, conferma email e reset nel linguaggio editoriale delle
  altre pagine pubbliche.
- Font self-hosted: nessuna richiesta a terze parti.
- Il bundle delle animazioni editoriali viene caricato solo dove serve.
- Secondo strato CSRF oltre al cookie SameSite; contrasto dei colori corretto;
  request id nei log e nelle risposte per assistenza.
- Export dei dati dell'account anche via API.

### Verifiche

- Lint, type check, suite Python (anche su Postgres), test JavaScript, build
  del frontend, `flutter analyze`, `flutter test` e build Android eseguiti
  dal workflow di rilascio prima della firma.
- APK firmati separati per ABI (arm64-v8a, armeabi-v7a, x86_64), con checksum
  SHA-256 accanto a ogni file.
