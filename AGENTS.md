# AGENTS.md

Runbook for maintaining / re-deriving this client. Copel has no official API;
everything here targets the private endpoints used by the Copel mobile app
(`com.copel.mbf`, iOS, Flutter, v4.7.0). Redo this when the app bumps versions,
rotates keys, or changes endpoints.

Account-specific values (`COPEL_CPF`, `COPEL_PASSWORD`, `DEVICE_ID`, `COPEL_ID`,
`UC`, `chaveAcesso`) are personal and live in `.env` — never commit them. The
static app values below are the same for every install and are already in
`src/copel/config.py`.

## Layout and commands

A uv project, stdlib only. Code lives in `src/copel/`: `config.py` (CLI
default paths, static app values), `api.py` (HTTP client), `errors.py`
(exceptions), `db.py` (schema + sync),
`fmt.py` (pt-BR formatting), `analysis.py` (the report's findings),
`report.py` + `report.html` (the report), `cli.py` (`.env` + dispatch).

The package is a library too: only `cli.py` reads `.env` or the environment,
and only `cli.py` raises `SystemExit`. Everything else takes credentials and
paths as arguments and raises `copel.errors.CopelError` subclasses.

```sh
uv run copel sync                          # or report / dia / hora / consumo / ...
uv run python -m unittest discover -s tests
uvx ruff check --select F,E9 src/           # catches undefined names after a move
```

Paths are resolved against the **current working directory**, so run the
commands from the project directory.

## Releasing

GoReleaser publishes a wheel, an sdist, and a multi-arch image on `v*` tags.
CI is `.github/workflows/{ci,release}.yml`, all actions SHA-pinned. The config
is **OSS-compatible** — keep it that way, and validate with the OSS schema, not
`schema-pro.json`:

```sh
goreleaser release --snapshot --clean --skip=sign,publish
git checkout -- pyproject.toml uv.lock     # the before hook rewrites both
```

Things that cost time to work out, so don't rediscover them:

- **The `uv` builder only does `buildmode: wheel|sdist`.** There is no native
  binary; the only supported target is `none-any`.
- **The wheel version comes from `pyproject.toml`, not the tag.** A `before`
  hook runs `uv version` to stamp it. Snapshots can't use `{{ .Version }}`
  (`0.0.0-SNAPSHOT-abc` is not PEP 440), hence the `.dev0+{{ .ShortCommit }}`
  branch. Prerelease tags are fine: `0.2.0-rc1` normalises to `0.2.0rc1`.
- **The Docker build context is a temp dir laid out as `<os>/<arch>/<file>`**,
  and it does *not* contain the source tree. So the Dockerfile needs
  `ARG TARGETPLATFORM` + `COPY $TARGETPLATFORM/*.whl`. A bare `COPY *.whl`
  matches nothing and buildx reports it as *succeeding*, failing later at `pip
  install` with `Invalid wheel filename (wrong number of parts): '*'`.
- **SBOMs can't cover wheels.** The `artifacts` selectors map to Go artifact
  types only — `binary` is `Binary|UploadableBinary|UniversalBinary`, so the
  `Wheel` and `Source Dist` types match nothing and the pipe silently logs
  "no artifacts matching current filters". Don't add an `sboms` block back.
- **`before.hooks` must use the plain string form**; the `- cmd:` object form
  is Pro-only.
- The lint gate is `--select F,E9` on purpose. The wider rule set flags
  pre-existing style issues; cleaning those up is a separate change.

## Language

Anything a user reads must be in **Brazilian Portuguese (pt-BR)**: the HTML
report, CLI output, error messages, and labels. Format numbers, dates and money
in pt-BR too (`1.234,5`, `dd/mm/aaaa`, `R$ 1.204,58`).

Everything else stays in **English**: code, identifiers, comments, docstrings,
this file, the README, and commit messages.

## Report design

The HTML report follows a **clean minimalist** system: light and airy, white
surfaces, soft grey borders, a restrained greyscale palette with **one** accent
colour, and generous editorial whitespace. When in doubt, remove elements
instead of adding them. Do not introduce styles outside this system.

Tokens live in `:root` in `src/copel/report.html`; use them, don't hardcode:

- greyscale `--ink #0f172a` (17.4:1 on white), `--ink-2 #475569` (8.6:1),
  `--ink-3 #64748b` (5.6:1, smallest text only); surfaces `--bg #fbfbfc` /
  `--surface #ffffff`; `--border #e6e8ec`
- the one accent is `--accent #0e7490` (5.0:1) — figures, links, list markers
- `--ocean` is a cool gradient `#1e3a8a → #0d9488`, reserved for **data fills**
  and the header rule. It is not a second accent; never use it for text or
  chrome. Highlighting inside a chart (outlier days) uses ink, not a new hue.
- `--radius: 16px`, two stacked elevation shadows (`--shadow-1`, `--shadow-2`),
  `--mono` (JetBrains Mono) for everything

Both pages follow the OS colour scheme (`color-scheme: light dark`). There is
no toggle: `@media (prefers-color-scheme: dark)` re-declares the same tokens in
`:root`, and nothing else in the CSS knows about the scheme. Dark values, with
contrast on `--surface` / `--bg`:

- `--bg #0b0f17`, `--surface #111827`, `--border #243044`
- `--ink #f1f5f9` (16.2:1 / 17.5:1), `--ink-2 #cbd5e1` (12.0:1 / 12.9:1),
  `--ink-3 #94a3b8` (6.9:1 / 7.5:1)
- `--accent #22d3ee` (9.8:1 / 10.6:1), still the one accent
- `--ocean` is `#3b82f6 → #14b8a6` (4.8:1 / 7.1:1 against the surface), lighter
  so data fills stay visible; shadows are black-based

Chart.js draws on canvas and cannot read CSS variables. The `THEMES` table in
each page's script mirrors the tokens (keep both in sync), `applyTheme()` feeds
it to `Chart.defaults`, and a `prefers-color-scheme` change listener re-renders.
Colours that must follow the scheme in CSS (heatmap cells) use
`color-mix(... var(--accent) ...)` instead of hardcoded RGB.

**PDFs are always light.** They are printed on white, so `pdfCharts` in
`report.html` maps every colour back to its `THEMES.light` value
(`lightColor`). Never pass a live dark-mode colour to `pdf.js`.

Layout is a centred column (`.wrap`) with sections separated by large vertical
rhythm rather than rules or boxes. Below 1040px it is a **single column, max
720px**; from 1040px it widens to **1160px**. **Every chart gets its own row at
every width.** Summary cards and short text summaries may use columns, but
never place charts side by side.

**`.wrap` is a class, so it outranks bare element selectors.** Styling
`main`/`footer`/`header` padding without the class — `main { padding-top }`
vs `main.wrap { padding-top }` — silently loses to `.wrap`'s shorthand. This
has now bitten the footer and the main grid.

Sections are hidden when their data is missing, so never pin anything with
`grid-row`; let the grid auto-flow.

Keep contrast accessible: any new colour needs ≥4.5:1 on its surface (white in
light mode, `--surface` in dark mode), checked, and noted like the tokens above.

Verify visually before calling a change done — render it and look at it, at
more than one width (1440, 1040, and just under the 1040 breakpoint), in both
colour schemes (`--force-dark-mode --blink-settings=preferredColorScheme=1`
for dark):

```sh
uv run copel report
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless \
  --disable-gpu --virtual-time-budget=9000 --window-size=1440,1300 \
  --screenshot=/tmp/s.png "file://$PWD/copel-report.html"
```

To catch JS errors (a broken chart renders as blank, not as a failure), wrap the
script in `try/catch` writing to `document.title` and read it back with
`--dump-dom`. A Node DOM stub is not enough: it stubs `Chart` and misses whole
classes of error, like `Chart.defaults.scales.category.grid` being undefined
until the first merge (use `Chart.defaults.set(...)`).

### Printing

There is deliberately **no print stylesheet**. The report is a screen document;
don't add `@media print` back.

Both pages download PDFs directly through jsPDF, with native text and vector
charts. Shared pagination, chart drawing, and download handling live in
`src/copel/pdf.js`; `bill_pdf.js` and `report_pdf.js` assemble their respective
documents. Keep each PDF chart together on one page and on its own full-width
row. The report reuses the plotted series rather than recalculating its metrics.

## TL;DR of the working flow

Everything works from **CPF + password alone** — no device capture needed:

1. `POST {BASE_WWW}/app/v3/dispositivo/registrar` `{deviceId, so:"I", token:"", notificacao:false}`
   with a **synthetic random 64-hex `deviceId`** → `copelId` (paired with that
   deviceId). Registration needs no real push token; the old `0020` failures were
   a wrong `so` value / missing `notificacao`, not the token.
2. `POST {BASE_AUTH}/auth/authorize` `{documento, copelId, deviceId, senha}`
   with `x-api-key` + Basic → `chaveAcesso` (JWT `iss:auth0`, ~20 min) + `refreshToken`.
   CPF+password identify the account; the `(copelId, deviceId)` pair must match a
   registration (so reuse one — the client persists it in `.copel_state.json`).
3. Send `chave-acesso: <chaveAcesso>` on data calls.

Static values (from the APK + Firebase Remote Config):

- `BASE_WWW  = https://www.copel.com/mblweb/ws/rest`
- `BASE_API  = https://api.copel.com/appcopel/dis/mbl/mbl-rei-api`
- `BASE_AUTH = https://api.copel.com/appcopel/hol/pcm/pcm-auth-api`
- `authorization: Basic bWJsYXBwMjU6QHI0KmEmVTNDTGN1TG8=`  (`mblapp25:@r4*a&U3CLcuLo`)
- `x-api-key: maN6gxYo1PKnJYR1T5wMc1KJ3AHS3GhwJj2mkwinG05TuI1E`  (`api_key_prd`)
- app headers: `origem: MBF`, `info-app-versao: 4.7.0`, `info-so: ios`,
  `user-agent: Dart/3.13 (dart:io)`

## Data endpoints

- daily, open cycle only:
  `GET {BASE_WWW}/v2/smart/consumo/mensal/{uc}/atual/listar`
  → `{"consumos":[{"data":"DD/MM/YYYY","consumo":kWh}, ...]}`. Here `atual` is a
  literal segment, not a selector. Empty right after a cycle rolls over.
- daily, past cycles:
  `GET {BASE_WWW}/v2/smart/consumo/mensal/{uc}/mesAnoRef/{m}/{yy}/listar`
  → same shape. **Month non-zero-padded, year two digits** (`mesAnoRef/9/26` is
  the cycle billed as 09/2026) — that encoding is why every guess with a
  four-digit year missed it. Serves roughly the **last 7 cycles**; anything
  older, *and the currently open cycle*, answers `444 {"mensagem":"Período
  informado não permitido."}`, so both routes are needed. `db.sync` walks back
  from the current month and stops after `DAILY_BACKFILL_STOP_AFTER` refusals,
  so it discovers the real window instead of assuming one.

  Copel does not publish a reading for every day of a cycle — observed coverage
  ran from 12/29 to 28/32 days, i.e. 7-57% of the billed kWh missing. That is
  the API's own gap, not a sync failure, so never infer a trend from comparing
  daily *totals* across cycles; `db.ciclos_incompletos()` reconciles each cycle
  against its invoice and both the CLI and the report surface the shortfall.
- hourly (one day; date parts non-zero-padded, after a literal `data/` segment):
  `GET {BASE_WWW}/v2/smart/consumo/diario/{uc}/data/{d}/{m}/{yyyy}/listar`
  → `{"consumos":[{"hora":"HH:00:00","consumo":kWh}, ...]}`. Lagged rolling
  window (~previous 2 weeks); recent and old days come back all-zero, and some
  meters never populate it. The hour sums are lower than the `mensal` daily
  totals: ~33% on complete days for a three-phase UC, consistent with the feed
  covering one phase (unconfirmed). Some days stop mid-day and pad the rest
  with `0.00`, and re-fetching returns the same cut-off; the report treats a
  zero run reaching 23h as not reported. Midday zeros are real on a GD (solar)
  UC — every kWh here is grid import, not total household consumption.
- monthly per year:
  `GET {BASE_API}/grafico-consumo/uc/{uc}?anoReferencia={YYYY}`
  → `{"dadosConsumo":[{"mesReferencia","consumoTotalMes","valorFatura","consumoDia":[...]}]}`
  **Fresh readings confirmed on 08/10/2026:** the open cycle now includes
  `consumoDia` records with `dataRegistro` (day number only), `consumoTotalDia`,
  and `consumoHora` (`horaRegistro: "HH:00"`, `consumo`). It supplied 06/10
  with 24 hours and 07/10 through 20h, while the smart routes stopped at 05/10.
  Hour sums matched the corresponding daily totals. Closed months checked
  (2025 and January–September 2026) still had empty arrays.

  Resolve day numbers as a strictly increasing date sequence against
  `dataInicioFaturamento` and `dataFimFaturamento` (today for an open cycle),
  not the billing reference's calendar month; cycles can start and end on the
  same day of the month (e.g. `24/10`–`24/11`), and closed cycles can include a
  trailing partial reading on `dataFimFaturamento + 1 day`. Fail explicitly if
  no unique sequence exists in that period.
  Refresh these hourly snapshots on every sync; unlike the smart feed, absent
  hours are omitted rather than zero-padded. `consumo_hora.source` distinguishes
  `grafico` from `smart`, so the report preserves actual reported zeros.
  Import daily totals only when all 24 hours are reported, keeping partial
  days out of daily averages. Keep the old routes for history and fallback.
  Open-cycle totals have no invoice amount/end date; cache them but never
  show them as a finished invoice.

  The same fresh data worked with both 4.7.0 and 4.7.4 headers; no key/header
  rotation was needed. iOS 4.7.4 (07/10) added consumption widgets. Android
  4.7.3 adds `/lista-ucs-gcp` as a binary string, but its full URL is unconfirmed;
  it returned 404 directly under `BASE_API`. Do not treat that fragment as a
  working endpoint.
- available years: `GET {BASE_API}/grafico-consumo/anos-filtro?uc={uc}`
- UC list: `GET {BASE_WWW}/uc/v3/listar`
- invoices: `GET {BASE_WWW}/fatura/v3/documento/{cpf}/listar`
- home cards (incl. `cardSmart`): `GET {BASE_WWW}/v3/cards/uc/{uc}/listar`
- smart invoices: `GET {BASE_WWW}/v2/smart/faturas/ultimas/{uc}/listar`

## The app and its protections

Flutter (Dart AOT in `libapp.so`) with, in `config.arm64_v8a.apk`:
`libpairipcore.so` (Google Play Integrity) and `libtoolChecker.so` (tamper/root
check). Observed defences, in order of pain:

1. **Launch-time proxy detection** — quits if a system HTTP proxy is set.
2. **Per-request proxy bypass** — ignores the system proxy for its own requests.
3. **Certificate pinning** — on `api.copel.com` and `www.copel.com`; escalates
   after it senses tampering, then pins on every launch.

Consequence: a normal HTTP proxy (mitmproxy in regular mode) captures nothing.

## Getting the APK

Use EFF's `apkeep` (avoids the fake "app store installer" downloads):

```sh
brew install apkeep
apkeep -a com.copel.mbf -d apk-pure .    # -> Copel_<ver>_*.xapk (split-APK bundle)
```

The `.xapk` is a zip of split APKs. The Dart code and native libs are in
`config.arm64_v8a.apk`:

```sh
unzip -o Copel_*.xapk config.arm64_v8a.apk -d apk
unzip -o apk/config.arm64_v8a.apk lib/arm64-v8a/libapp.so -d apk
strings -n 4 apk/lib/arm64-v8a/libapp.so | grep -iE 'copel\.com|/mblweb/|mbl-rei|/v2/smart|/auth/'
```

Endpoint paths are plaintext strings in `libapp.so` (Flutter interns them, so a
full URL is assembled from separate segments — grep for pieces). API keys are
NOT in the binary; they come from Firebase Remote Config (below).

`jadx -d out apk/com.copel.mbf.apk` decompiles the Kotlin plugins (readable),
e.g. `flutter_udid` returns the raw platform id: Android `Settings.Secure.ANDROID_ID`,
iOS `identifierForVendor`. `deviceId` sent to Copel is `sha256(that id)` (64 hex).

## Pulling API keys from Firebase Remote Config

The app's Firebase config (public, from the capture / `GoogleService-Info`):
project `copelmbf`, google api key `AIzaSyBDfxg_msMWF8R8ZjkV-5OdMogXJA1gB9w`,
app_id `1:783286990805:ios:0f65eee16ff94055036f5c`.

Register a Firebase installation, then fetch Remote Config; the response
includes `api_key_prd`, `tracking_api_key_prd`, `credential*`, and feature flags:

```python
# POST https://firebaseinstallations.googleapis.com/v1/projects/copelmbf/installations
#   headers: x-goog-api-key: <google api key>
#   body: {"fid": <22-char b64url>, "appId": <app_id>, "authVersion":"FIS_v2", "sdkVersion":"i:12.17.0"}
# -> authToken.token
# POST https://firebaseremoteconfig.googleapis.com/v1/projects/copelmbf/namespaces/firebase:fetch?key=<google api key>
#   headers: x-goog-firebase-installations-auth: <authToken.token>
#   body: {"app_instance_id": <fid>, "app_instance_id_token": <authToken.token>, "app_id": <app_id>, ...}
# -> {"entries": { "api_key_prd": "...", ... }}
```

## Intercepting live traffic (when static analysis isn't enough)

Because the app bypasses HTTP proxies, use **mitmproxy WireGuard mode** — a VPN
tunnel the app cannot bypass, with no system proxy for it to detect.

```sh
brew install --cask mitmproxy
mitmweb --mode wireguard --set listen_port=51820 \
        --web-host 127.0.0.1 --web-port 8081 --no-web-open-browser \
        --save-stream-file capture.mitm
```

On the phone:

1. Trust the mitmproxy CA: browse to `http://<mac-ip>:<port>/` serving
   `~/.mitmproxy/mitmproxy-ca-cert.pem`, install the profile, then
   Settings → General → About → **Certificate Trust Settings** → enable it.
   (`http://mitm.it` is bypassed by iCloud Private Relay; serve the cert from a
   local address instead.)
2. Install the **WireGuard** app, scan the QR mitmweb shows, turn the tunnel on.

Passthrough for pinned hosts (so the app opens while you still capture the rest):
a `tls_clienthello` addon that sets `data.ignore_connection = True` for any SNI
that previously raised `tls_failed_client`. Never pass through `www.copel.com`
(it carries the REST data and is interceptable in the first-launch grace window).

Read a capture offline (no network needed):

```sh
mitmdump -nr capture.mitm -s dump_addon.py -q
```

Tip: force-close all other apps first — shopping/WhatsApp/etc. bury the signal.

## Auth flow details (from a full-login capture)

- **Device registration** `POST {BASE_WWW}/app/v3/dispositivo/registrar`
  `{deviceId:<64hex>, so:"I", token:"", notificacao:false}` (Basic auth only,
  no CPF in the body) → `{copelId, deviceId, ...}`. A **synthetic random
  deviceId registers with an empty token** and gets a fresh `copelId` — this is
  what lets the client work from CPF+password alone. (The real app sends its FCM
  push token, but it is not required. Earlier `0020` failures were a wrong `so`
  value / missing `notificacao`, not the token.) `copelId` is assigned per
  device at registration.
- **Login** `POST {BASE_AUTH}/auth/authorize`
  `{documento, copelId, deviceId, senha}` → `{name, chaveAcesso, validade:20, refreshToken}`.
  `chaveAcesso` is a JWT `sub: "<cpf>;<copelId>;<sha256 device hash>"`. The
  `(copelId, deviceId)` must be a matched pair from one registration, else
  `0026 "Identificador Copel e dispositivo não conferem"`.
- **Login failures are `401`** with a business code in the body (observed
  14/12/2026): wrong password `2121 "Senha inválida."`, unknown CPF `2122
  "Cadastro não autenticado, ..."`. A single wrong attempt did not lock the
  account. The library maps 401/403 on login to `CopelAuthError`.

## Gotchas and dead ends

- **Two API keys.** `api_key_prd` (`maN6gx…`) for auth + data; a separate
  `tracking_api_key_prd` for telemetry. Using the wrong one on a data/auth call
  returns Apigee `401 "Invalid ApiKey for given resource"`. Our first extractor
  grabbed the telemetry key by accident — that cost hours.
- **Everything on `api.copel.com` needs a valid `chaveAcesso`.** Missing/expired
  token also surfaces as `"Invalid ApiKey for given resource"` (misleading), not
  a 401 about the token. `chaveAcesso` expires in ~20 min.
- **Daily data lives on `www.copel.com/mblweb`, not the Apigee host.** All
  `api.copel.com/.../mbl-rei-api/v2/smart/...` probes 404 (that proxy only
  exposes `grafico-consumo` + `informe-consumo-gcp`).
- **`informe-consumo-gcp` → `RIC19 "não é REI GCP"`** was observed in the
  original investigation. `grafico-consumo`'s `consumoDia` was empty then,
  but now supplies fresh daily/hourly readings (see Data endpoints).
  The smart `atual` route remains useful for the rest of the current cycle.
- **Hourly date format.** The `diario` route splits the date into non-zero-padded
  segments after a literal `data/`: `.../diario/{uc}/data/{d}/{m}/{yyyy}/listar`.
  Earlier guesses failed because `dd/MM/yyyy` in one segment hits Tomcat's
  encoded-slash rejection (`400`), and other single tokens `404`. Found by
  capturing a single-day tap in "minha energia".
- **Past-period daily: solved, via `mesAnoRef` (see Data endpoints).** It was
  found by capturing a tap on a previous invoice in "minha energia", after
  ~40 blind probes had failed. The lesson is in the runbook already: **capture,
  don't guess.** String-grepping `libapp.so` proves a fragment *exists* but
  never reveals how the URL is assembled, because Flutter interns the pieces —
  `mesAnoRef` sits in the binary nowhere near the path it belongs to, and
  dumping neighbouring strings by index returns unrelated noise.

  Ruled out for real, don't redo:
  - every other `mensal/{uc}/{X}/listar` selector (`anterior`, `ultimo`, numeric
    indexes, `092026`, the invoice number, `periodo/...`, `data/...`, v1/v3).
  - a four-digit year on `mesAnoRef` — it must be two digits.
  - daily older than ~7 cycles: `444 "Período informado não permitido."` for
    every month probed back to 2016. It is a rolling server window, not a
    meter-age or data-availability effect.
  - `/relatorio-consumo/referencia/`, `/v3/energia/uc/`, `/v2/energia/` — real
    strings in `libapp.so`, but every shape probed 404s on `BASE_WWW` (bare,
    `/v2`, `/v3`, `/v2/smart`) and on `mbl-rei-api`. Still unexplored by
    capture; `podeBaixarRelatorioConsumo` + `dataReferenciaMinimaRelatorioConsumo:
    "09/2016"` in `uc/v3/listar` suggest a downloadable report reaching much
    further back than 7 cycles.
  - The full service list under `api.copel.com/appcopel` is `dis/mbl/{mbl-rei-api,
    mbl-distributed-generation-api, mbl-power-outage-api,
    mbl-troca-titularidade-api}`, `dis/elt/dis_uc_addresses/_search` and
    `hol/pcm/{pcm-auth-api, pcm-assistant-app-api, pcm-installment-api}`.
- **Backend echoes doubled paths in 4xx errors** (`.../x/x`); it's cosmetic, not
  a routing signal. Distinguish real cases by `404` (no route) vs `400` (route
  ok, bad params). On `api.copel.com` the `404` body is Spring JSON that echoes
  the (doubled) path, which is a quick way to confirm you hit the right service.
  Copel's own business errors come back as `444` with a `{"codigo","mensagem"}`
  body — a `444` means the route exists and answered.

## Tools

`uv`, `mitmproxy` (cask), `apkeep`, `jadx`, `unzip`/`strings`. The client itself
is stdlib only — keep `dependencies` in `pyproject.toml` empty.
