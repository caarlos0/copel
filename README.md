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
python3 copel.py sync            # default: update copel.sqlite (monthly + daily + hourly)
python3 copel.py report [file]   # self-contained HTML report with charts
python3 copel.py dia             # print stored daily kWh
python3 copel.py hora [D/M/Y]    # hourly kWh for a day (default: yesterday)
python3 copel.py consumo         # monthly history from the API (table)
python3 copel.py json            # monthly history as JSON, one entry per UC
python3 copel.py csv > out.csv   # monthly history as CSV
python3 copel.py faturas         # invoices
```

`report` reads `copel.sqlite` and writes `copel-report.html` (Chart.js via CDN):
monthly usage & cost, daily usage, hourly profile and series, a daily-vs-hourly
discrepancy chart, and computed insights (peaks, average cost, year-over-year).

### Multiple consumer units (UCs)

With no `UC` in `.env`, every command covers every UC on the account: `sync`
stores each one (rows are keyed by `uc`), `consumo`, `dia` and `hora` print one
block per UC, `csv` has a leading `uc` column, and `json` is a list of
`{"uc", "consumo"}` objects. The report embeds all UCs and shows a selector to
switch between them (the choice is kept in the URL, e.g. `copel-report.html#uc=123456`).
Set `UC=` in `.env` to restrict everything to a single unit.

Query the database directly for dashboards:

```sh
sqlite3 copel.sqlite "SELECT data, consumo_kwh FROM consumo_dia ORDER BY data"
sqlite3 copel.sqlite "SELECT data, hora, consumo_kwh FROM consumo_hora ORDER BY data, hora"
```

### Keeping history complete

Both feeds are windowed, so run `sync` regularly (for example a daily
`cron`/`launchd` job) and the tables accumulate history over time:

- **daily** is exposed only for the current open billing cycle (~last 20-30 days).
- **hourly** is a lagged, rolling window (roughly the previous ~2 weeks); `sync`
  looks back `HOURLY_LOOKBACK_DAYS` (45) and stores each day once it appears.
  Some meters report daily totals only, so hourly may be empty.

## Database

`copel.sqlite`:

- **`consumo_dia`** — `uc`, `data` (ISO `YYYY-MM-DD`), `consumo_kwh`, `updated_at`.
- **`consumo_hora`** — `uc`, `data`, `hora` (`HH:00:00`), `consumo_kwh`, `updated_at`.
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
   - hourly: `GET /mblweb/ws/rest/v2/smart/consumo/diario/{uc}/data/{d}/{m}/{yyyy}/listar`
   - monthly: `GET .../mbl-rei-api/grafico-consumo/uc/{uc}?anoReferencia={year}`

   `uc` is auto-discovered from `GET /mblweb/ws/rest/uc/v3/listar`.

## License

[MIT](LICENSE.md)
