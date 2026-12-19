## b-lance 1.9.7 (versionCode 50)

Aggiornamento in-place dalla 1.9.6: stessa chiave di firma, nessuna
disinstallazione necessaria.

### App

- **QR nel riepilogo condiviso**: oltre al link, si può far inquadrare il
  codice da un altro telefono. Il foglio è scorrevole e non va più in overflow.
- **Ripristino** di spese e pagamenti annullati per errore, come sul sito.
- **CSV del gruppo** nello stesso formato dell'export del sito.
- **Amici**: codice personale, richieste in arrivo e rimozione.
- Il token di sessione sta nell'archivio cifrato di Android e i dati non
  finiscono nei backup di sistema.

### Web

- **Prima risposta molto più veloce**: da 8 s a freddo a circa 0,5 s; non si
  rifà più lo setup dello schema a ogni avvio e i cambi non bloccano la pagina.
- **App links corretti**: l'assetlinks pubblicato ora corrisponde davvero alla
  firma degli APK, quindi i link /join possono aprire l'app.
- **Banner statistiche meno invadente**: compare dopo il primo scroll, sta su
  una riga sola e non copre il contenuto.
- **Sicurezza**: secondo strato CSRF su Origin/Referer, password minimo 8 con
  rifiuto di quelle comuni, limiti di lunghezza su nome/email/descrizione.
- **Contrasti** corretti nell'area app e nelle pagine informative; recupero,
  verifica e reset nel linguaggio editoriale.
- Bundle JS diviso in chunk cacheabili: 603 kB → 393 kB totali (134 kB gzip).

### Verifiche

- Lint, type check, suite Python (anche su Postgres), test JavaScript, E2E
  Playwright, build del frontend, `flutter analyze`, `flutter test` e build
  Android eseguiti dal workflow di rilascio prima della firma.
- APK firmati per ABI e universale, con checksum SHA-256 accanto a ogni file.
