"""Default CLI paths and the static app values.

The CLI keeps its data files in the working directory, so the commands are
meant to be run from the directory that holds copel.db. The library takes its
paths as arguments and never reads these.
"""

import os

ROOT = os.getcwd()
DB_PATH = os.path.join(ROOT, "copel.db")
STATE_PATH = os.path.join(ROOT, ".copel_state.json")
REPORT_PATH = os.path.join(ROOT, "copel-report.html")
BILL_PATH = os.path.join(ROOT, "copel-bill.html")
ANEEL_FLAGS_PATH = os.path.join(ROOT, ".copel_bandeiras.csv")

# Static values shared by every install of the Copel app (v4.7.0), extracted
# from the public APK and its Firebase Remote Config. Not account secrets.
BASE_WWW = "https://www.copel.com/mblweb/ws/rest"
BASE_API = "https://api.copel.com/appcopel/dis/mbl/mbl-rei-api"
BASE_AUTH = "https://api.copel.com/appcopel/hol/pcm/pcm-auth-api"
BASIC = "Basic bWJsYXBwMjU6QHI0KmEmVTNDTGN1TG8="
X_API_KEY = "maN6gxYo1PKnJYR1T5wMc1KJ3AHS3GhwJj2mkwinG05TuI1E"

# Legacy smart hourly data is a lagged window (roughly the previous ~2 weeks). Look
# back this many days each sync -- enough to cover the window and its lag, since
# a day that falls out of it never returns data no matter how often it is asked.
# Already-captured days are skipped here; fresh grafico-consumo hours are refreshed.
HOURLY_LOOKBACK_DAYS = 21

# Past billing cycles to re-fetch the daily series for, via the mesAnoRef
# route. The backfill walks back from the current month and stops once Copel
# has refused this many cycles in a row, so it discovers the real window
# instead of assuming one (observed: ~7 cycles, older ones answer 444
# "Período informado não permitido."). The floor is the oldest reference the
# app itself offers, from `dataReferenciaMinimaRelatorioConsumo`.
DAILY_BACKFILL_STOP_AFTER = 3
DAILY_BACKFILL_FLOOR = (9, 2016)

