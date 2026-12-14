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
uv run copel bill [file]     # monthly bill HTML with a month/year selector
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
  and how far the hourly feed diverges from the daily totals (on complete days).
  Reading cutoffs are visible beside the header, separately from the HTML's
  generation time. Detailed source limitations can be expanded near the top.
- **Why the bill changed** — the change in the latest invoice split into a
  consumption effect and an effective-cost-per-kWh effect (invoice ÷ kWh, which
  includes taxes, charges and any solar/GD credits, so it is *not* the tariff).
- **Current cycle projection** — kWh measured so far, projected close, and a
  rough invoice range from recent effective costs. The solid line sums only
  published readings; the dashed line includes estimates for missing days and
  the projected remainder. Expired inferred cycles are not shown as current.
- **Goal and daily allowance** — the kWh/day budget needed to finish the cycle
  below target (`META_REDUCAO_PCT`, default 10%), shown in the headline cards.
  Remaining days are counted after the report date, not after the last reading,
  so the allowance applies from the following day. Unreported elapsed days are
  explicitly estimated using the observed daily average.
- **Trends and outliers** — last 7 days vs the 7 before, same cycle last year,
  weekday/weekend split, days above the IQR fence, effective cost over 12 months.
- Charts for normalized consumption (kWh/day), monthly usage & cost, daily usage,
  hourly profile and series, and the daily-vs-hourly discrepancy.

Monthly comparisons are normalized to **kWh/day** using the billing dates, so
longer cycles don't look like worse habits. Missing days and hours retain their
calendar positions as gaps, and genuine zeros remain zero. Sections with no
data are omitted. Every chart has an accessible name and an expandable,
keyboard-accessible table of its plotted values, with pt-BR number formatting.
The footer's **baixar PDF** link downloads the selected UC's report directly,
using the same PDF renderer as `bill`: selectable text, vector charts, A4
pagination, and numbered pages. It includes the summary, findings, plotted
series, and data-quality caveats. Interactive data tables remain in the HTML;
the PDF does not screenshot the page or open the browser's print dialog.

`bill` reads the same database and writes `copel-bill.html`. It embeds every
stored bill and provides selectors for the reference month/year and, when
needed, the UC. Each bill shows its billed kWh, BRL value, effective R$/kWh,
the available daily readings across the actual billing period, and an hourly
heatmap for every day captured by the hourly feed. When the open cycle has
daily readings, it appears first with usage so far, daily average, projected
close, remaining days, and a rough BRL estimate based on recent effective
costs. The command also refreshes ANEEL's official tariff-flag history, caches
it in `.copel_bandeiras.csv`, and matches every day of the billing cycle. A
cycle that crosses a flag change shows each flag and its number of days;
months not yet published by ANEEL are identified as missing instead of guessed.
The footer's **baixar PDF** link generates and downloads the selected period
directly in the browser, without opening the print dialog. The PDF has its own
A4 layout, selectable text, vector charts, tariff-flag details, and numbered
pages. It does not capture the browser viewport or split charts across pages.

Each report chart occupies its own row, at every viewport width. Below 1040px
the content is at most 720px wide; at 1040px and above it widens to 1160px.
Summary cards and short text summaries can share rows, but charts never sit
side by side. The PDF also places each chart on a separate full-width row.

Report regression tests include native Chromium layout, keyboard, table, and
UC-switching checks when Chrome/Chromium and Node are installed. These checks
record chart configuration without fetching CDN assets; visual verification
with real Chart.js remains part of the report-design runbook in `AGENTS.md`.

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

The detailed feeds are windowed, so run `sync` regularly (for example a daily
`cron`/`launchd` job) and the tables accumulate history over time:

- **fresh daily/hourly readings** come from the nested `consumoDia` and
  `consumoHora` arrays in `grafico-consumo`. `sync` refreshes these snapshots
  on every run, even for previously captured days. Day numbers are resolved
  against the actual billing dates, including month/year boundaries.
  Missing hours stay missing; reported zeros remain zero. Only fresh days with all
  24 reported hours enter the daily table, so a partial day does not lower
  daily averages or cycle projections. The `hora` command prefers this feed
  and identifies partial readings. Once a fresh snapshot leaves the API
  window, `hora` retains its cached readings instead of replacing them with
  the legacy feed.
- **daily history** still comes from two smart routes: the open billing cycle, plus a backfill over
  the past cycles Copel still serves (observed: the last **7**). `sync` walks
  back until the API refuses a few in a row, so a fresh database picks up
  roughly six months of daily history on its first run.
- **legacy hourly history** is a lagged, rolling window (roughly the previous ~2 weeks); `sync`
  looks back `HOURLY_LOOKBACK_DAYS` (21) and stores each day once it appears.
  Days older than the window never come back, so a longer lookback only costs
  requests. Some meters report daily totals only, so hourly may be empty.

As observed on 8 October 2026, the fresh feed contained 6 October in full and
7 October through 20:00, while both smart feeds stopped at 5 October. Closed
months still had empty nested arrays; this is not a new historical backfill.
Open-cycle monthly totals are cached but are not shown as finished invoices.

> [!IMPORTANT]
> Daily history older than ~7 billing cycles is **unrecoverable** — the API
> answers `Período informado não permitido.` and there is no other route to it.
> The local database is the only place it survives, so keep `copel.db` and sync
> at least a couple of times a year.
>
> Copel also does not publish a reading for *every* day of a cycle; gaps of 10-50%
> of the billed kWh are normal. `sync` and the report both reconcile each cycle
> against its invoice and say so, because a partial cycle otherwise reads as a
> low month. Use the **monthly** chart, which comes from the invoice, to compare
> cycles; use the daily series for shape within a cycle.

## Using as a library

The package is also importable. The library reads no `.env` and no environment
variables: credentials and paths are arguments.

```python
from copel import Copel, CopelAuthError, CopelError, sync

client = Copel(cpf, password, state_path="/data/.copel_state.json")
try:
    summary = sync(client, "/data/copel.db")  # same work as `copel sync`
except CopelAuthError:
    ...  # wrong CPF or password
except CopelError as e:
    ...  # CopelAPIError has .status and .body
print(summary.daily_inserted, summary.hourly_days)
```

`state_path` keeps the registered device pair between runs; with `None` it
lives in memory and each new `Copel` registers a fresh device. `uc=` restricts
the client to one consumer unit, and `device_id=` / `copel_id=` pin a known
pair. Errors are `CopelAuthError` (login refused) and `CopelAPIError`
(unexpected status or body), both subclasses of `CopelError`. Network failures
surface as the standard library's `OSError` subclasses.

## Database

`copel.db`:

- **`consumo_dia`** — `uc`, `data` (ISO `YYYY-MM-DD`), `consumo_kwh`, `updated_at`.
- **`consumo_hora`** — `uc`, `data`, `hora` (`HH:00:00`), `consumo_kwh`,
  `source` (`grafico` or `smart`), `updated_at`. Existing databases migrate
  automatically, retaining their readings as `smart`.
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
   - monthly and fresh daily/hourly:
     `GET .../mbl-rei-api/grafico-consumo/uc/{uc}?anoReferencia={year}`
   - legacy daily: `GET /mblweb/ws/rest/v2/smart/consumo/mensal/{uc}/atual/listar`
   - legacy hourly: `GET /mblweb/ws/rest/v2/smart/consumo/diario/{uc}/data/{d}/{m}/{yyyy}/listar`

   `uc` is auto-discovered from `GET /mblweb/ws/rest/uc/v3/listar`.

## Layout

```
src/copel/
  config.py     the CLI's default paths and the static app values from the APK
  api.py        the HTTP client (device registration, login, data endpoints)
  errors.py     CopelError, CopelAuthError, CopelAPIError
  db.py         SQLite schema, the sync routine, stored-data lookups
  fmt.py        pt-BR number/date formatting and the date shapes in play
  analysis.py   the findings: bill change, cycle projection, goal, trends
  report.py     builds the report payload and fills the template
  report.html   the report template, with __PAYLOAD__ swapped in
  cli.py        .env loading, command dispatch and the commands themselves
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
