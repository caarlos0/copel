# copel

An unofficial client for [Copel](https://www.copel.com) (the electric utility
of Paraná, Brazil) that reads your own energy consumption and stores it in a
local SQLite database — including the **daily** kWh breakdown that the mobile
app shows but exposes through no public API.

Copel has no official API. This talks to the same private endpoints the mobile
app uses. Certificate pinning lives in the app, not on the server, so a normal
HTTPS client authenticates and reads data fine.

> **Disclaimer.** This is an unofficial, personal tool for accessing *your own*
> account data. It is not affiliated with or endorsed by Copel. Use it with your
> own credentials and at your own risk; private endpoints can change or break at
> any time.

## What you get

- **Daily consumption** (kWh per day) for the current billing cycle.
- **Monthly consumption** history (kWh and R$) back several years.
- Everything upserted into `copel.sqlite`, incrementally, so re-runs only write
  what changed.

## Requirements

- Python 3.9+ (standard library only — no dependencies).

## Setup

1. Create your `.env` and fill in your Copel login:

   ```sh
   cp .env.example .env
   ```

   Only `COPEL_CPF` and `COPEL_PASSWORD` are required. On first run the client
   registers a synthetic device, saves it to `.copel_state.json`, and reuses it
   thereafter; `DEVICE_ID`, `COPEL_ID`, and `UC` are optional overrides, all
   derived otherwise.

   `.env`, `.copel_state.json`, and `copel.sqlite` are git-ignored (secrets and
   personal data). The static app credentials are baked into `copel.py`; they
   are the same for every install and are not account secrets.

2. Run a sync:

   ```sh
   python3 copel.py sync
   ```

## Usage

```sh
python3 copel.py sync            # default: update copel.sqlite (monthly + daily)
python3 copel.py dia             # print stored daily kWh
python3 copel.py consumo         # monthly history from the API (table)
python3 copel.py json            # monthly history as JSON (for dashboards)
python3 copel.py csv > out.csv   # monthly history as CSV
python3 copel.py faturas         # invoices
```

Query the database directly for dashboards:

```sh
sqlite3 copel.sqlite "SELECT data, consumo_kwh FROM consumo_dia ORDER BY data"
```

### Keeping daily history complete

The daily endpoint only exposes the **current open billing cycle** (~last 20-30
days). Run `sync` regularly (for example a daily `cron`/`launchd` job) and the
`consumo_dia` table accumulates a full day-by-day history over time.

## Database

`copel.sqlite`:

- **`consumo_dia`** — `uc`, `data` (ISO `YYYY-MM-DD`), `consumo_kwh`, `updated_at`.
- **`consumo`** — monthly: `uc`, `mes_referencia`, `ano`, `mes`, `consumo_kwh`,
  `valor_fatura`, billing dates, and the full month object in `raw_json`.

## How it works

1. Register a synthetic device: `POST {BASE_WWW}/app/v3/dispositivo/registrar`
   with a random `deviceId` returns a paired `copelId` (no push token needed).
   The pair is persisted in `.copel_state.json` and reused.
2. Mint a session: `POST pcm-auth-api/auth/authorize` with
   `{documento, copelId, deviceId, senha}` returns a short-lived `chaveAcesso`
   (~20 min).
3. Read data with that token:
   - daily: `GET /mblweb/ws/rest/v2/smart/consumo/mensal/{uc}/atual/listar`
   - monthly: `GET .../mbl-rei-api/grafico-consumo/uc/{uc}?anoReferencia={year}`

   `uc` is auto-discovered from `GET /mblweb/ws/rest/uc/v3/listar`.

## License

[MIT](LICENSE.md)
