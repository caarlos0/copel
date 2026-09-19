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
- Everything upserted into `copel.db`, incrementally, so re-runs only write
  what changed.

## Requirements

- [uv](https://docs.astral.sh/uv/) and Python 3.9+. The client itself has no
  dependencies — standard library only.

Tests are standard-library `unittest` and need no account or network:

```sh
uv run python -m unittest discover -s tests
```

## Install

Running from a clone with `uv run copel ...` needs no install. Otherwise, grab
a wheel from the [releases](https://github.com/caarlos0/copel/releases):

```sh
uv tool install copel-*.whl
```

Or use the image, mounting the directory that holds your `.env` and `copel.db`:

```sh
docker run --rm -v "$PWD:/data" ghcr.io/caarlos0/copel sync
```

## Setup

1. Create your `.env` and fill in your Copel login:

   ```sh
   cp .env.example .env
   ```

   Only `COPEL_CPF` and `COPEL_PASSWORD` are required. On first run the client
   registers a synthetic device, saves it to `.copel_state.json`, and reuses it
   thereafter; `DEVICE_ID`, `COPEL_ID`, and `UC` are optional overrides, all
   derived otherwise. `META_REDUCAO_PCT` (default `10`) sets the reduction goal
   the report turns into a daily kWh allowance.

   `.env`, `.copel_state.json`, and `copel.db` are git-ignored (secrets and
   personal data). The static app credentials are baked into `src/copel/config.py`;
   they are the same for every install and are not account secrets.

2. Run a sync:

   ```sh
   uv run copel sync
   ```

   Every command reads `.env` and writes `copel.db` in the **current
   directory**, so run them from the project directory.

## Usage

```sh
uv run copel sync            # default: update copel.db (monthly + daily + hourly)
uv run copel report [file]   # single-file HTML report (pt-BR) with analysis + charts
uv run copel dia             # print stored daily kWh
uv run copel hora [D/M/Y]    # hourly kWh for a day (default: yesterday)
uv run copel consumo         # monthly history from the API (table)
uv run copel json            # monthly history as JSON, one entry per UC
uv run copel csv > out.csv   # monthly history as CSV, with a leading uc column
uv run copel faturas         # invoices
```

`report` reads `copel.db` and writes `copel-report.html`: one file with your
data embedded, but Chart.js and the fonts load from a CDN, so viewing it needs
internet access. It is an analysis, not just charts:

- **Data confidence first** — how stale each feed is, gaps in the daily series,
  and how far the hourly feed diverges from billed totals.
- **Why the bill changed** — the change in the latest invoice split into a
  consumption effect and an effective-cost-per-kWh effect (invoice ÷ kWh, which
  includes taxes and charges, so it is *not* the tariff).
- **Current cycle projection** — kWh measured so far, projected close, and a
  rough invoice range from recent effective costs.
- **Goal and daily allowance** — the kWh/day budget needed to finish the cycle
  below target (`META_REDUCAO_PCT`, default 10%).
- **Trends and outliers** — last 7 days vs the 7 before, same cycle last year,
  weekday/weekend split, days above the IQR fence, effective cost over 12 months.
- Charts for normalized consumption (kWh/day), monthly usage & cost, daily usage,
  hourly profile and series, and the daily-vs-hourly discrepancy.

Monthly comparisons are normalized to **kWh/day** using the billing dates, so
longer cycles don't look like worse habits. Sections with no data are omitted.

Printing the report (or saving it as PDF) gives a condensed **one-page A4**
summary: data confidence, the headlines, the key figures, why the bill changed,
the current cycle and the goal. The historical and exploratory charts are for
reading on screen and are left out of the print view.

### Multiple consumer units (UCs)

With no `UC` in `.env`, every command covers every UC on the account: `sync`
stores each one (rows are keyed by `uc`), `consumo`, `dia` and `hora` print one
block per UC, `csv` has a leading `uc` column, and `json` is a list of
`{"uc", "consumo"}` objects. The report embeds all UCs and shows a selector to
switch between them (the choice is kept in the URL, e.g. `copel-report.html#uc=123456`).
Set `UC=` in `.env` to restrict everything to a single unit.

Query the database directly for dashboards:

```sh
sqlite3 copel.db "SELECT data, consumo_kwh FROM consumo_dia ORDER BY data"
sqlite3 copel.db "SELECT data, hora, consumo_kwh FROM consumo_hora ORDER BY data, hora"
```

### Keeping history complete

Both feeds are windowed, so run `sync` regularly (for example a daily
`cron`/`launchd` job) and the tables accumulate history over time:

- **daily** is exposed only for the current open billing cycle (~last 20-30 days).
- **hourly** is a lagged, rolling window (roughly the previous ~2 weeks); `sync`
  looks back `HOURLY_LOOKBACK_DAYS` (21) and stores each day once it appears.
  Days older than the window never come back, so a longer lookback only costs
  requests. Some meters report daily totals only, so hourly may be empty.

## Database

`copel.db`:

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

## Layout

```
src/copel/
  config.py     paths, .env, and the static app values from the APK
  api.py        the HTTP client (device registration, login, data endpoints)
  db.py         SQLite schema, the sync routine, stored-data lookups
  fmt.py        pt-BR number/date formatting and the date shapes in play
  analysis.py   the findings: bill change, cycle projection, goal, trends
  report.py     builds the report payload and fills the template
  report.html   the report template, with __PAYLOAD__ swapped in
  cli.py        command dispatch and the commands themselves
```

## Releasing

Tagging `v*` runs [GoReleaser](https://goreleaser.com), which publishes a wheel,
an sdist, and a multi-arch image to `ghcr.io/caarlos0/copel`.

The wheel version comes from `pyproject.toml`, so a `before` hook stamps it with
the tag (`uv version`) at build time. That rewrites `pyproject.toml` and
`uv.lock` — throwaway in CI, but after a local build run:

```sh
goreleaser release --snapshot --clean --skip=sign,publish
git checkout -- pyproject.toml uv.lock
```

## License

[MIT](LICENSE.md)
