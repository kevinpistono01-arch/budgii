# Dati di Budgii su un server proprio

`budgii_data.py` (solo libreria standard di Python) salva `cfg.json` e `tx-<anno>.json` in una cartella
del server, al posto del repository GitHub. **Qui non ci sono dati.**

- L'app chiede `api/ping` allo stesso indirizzo da cui è aperta. Se il servizio risponde e ha i dati, usa
  quello e toglie il token dal dispositivo. Se la risposta è 404 (per esempio su GitHub Pages) usa GitHub.
- Con il servizio attivo ma vuoto, in Impostazioni compare **Sposta i dati su questo server**: copia i file
  da GitHub, li rilegge e li confronta. Su GitHub non cancella niente.
- Ogni salvataggio indica la versione letta: se nel frattempo è cambiata, il servizio risponde 409 e l'app
  rilegge e riapplica le modifiche. Le versioni precedenti restano in `history/`, compresse: le ultime 200 e
  poi l'ultima di ogni giorno.
- Accesso: solo dietro `tailscale serve`, che aggiunge l'intestazione `Tailscale-User-Login`; passa solo
  l'account in `BUDGII_ALLOWED_LOGIN`. Non pubblicare mai la porta del servizio.

nginx deve inoltrare `/api/` al servizio, senza cache, con il limite della richiesta adeguato:

```nginx
location /api/ {
    client_max_body_size 10m;
    proxy_pass http://data:8080;
}
```

Il blocco va messo prima delle regole che bloccano o riscrivono i percorsi. Esempio completo dei container in
`compose.example.yaml`. Test: `python3 -m unittest discover tests`.
