#!/usr/bin/env python3
"""Unofficial Copel client.

Mints a session from CPF + password and reads consumption data directly from
Copel's API. Certificate pinning lives in the app, not the server, so a plain
HTTPS client works.

Configuration lives entirely in .env (gitignored):
  COPEL_CPF        your login document
  COPEL_PASSWORD   your login password
  DEVICE_ID        optional; a synthetic one is generated and persisted in
                   .copel_state.json on first run
  COPEL_ID         optional; derived from the device id when omitted
  UC               optional; auto-discovered when omitted

Usage:
  python3 copel.py sync           incremental update of copel.sqlite (default)
  python3 copel.py report [file]  self-contained HTML report with charts
  python3 copel.py dia            daily kWh stored in the db (table)
  python3 copel.py hora [D/M/Y]   hourly kWh for a day (default: yesterday)
  python3 copel.py consumo        monthly consumption history from the API (table)
  python3 copel.py json           full monthly history as JSON (for dashboards)
  python3 copel.py faturas        invoices
  python3 copel.py csv > out.csv  monthly history as CSV
"""

import csv
import datetime
import json
import os
import secrets
import sqlite3
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(ROOT, "copel.sqlite")
STATE_PATH = os.path.join(ROOT, ".copel_state.json")

# Static values shared by every install of the Copel app (v4.7.0), extracted
# from the public APK and its Firebase Remote Config. Not account secrets.
BASE_WWW = "https://www.copel.com/mblweb/ws/rest"
BASE_API = "https://api.copel.com/appcopel/dis/mbl/mbl-rei-api"
BASE_AUTH = "https://api.copel.com/appcopel/hol/pcm/pcm-auth-api"
BASIC = "Basic bWJsYXBwMjU6QHI0KmEmVTNDTGN1TG8="
X_API_KEY = "maN6gxYo1PKnJYR1T5wMc1KJ3AHS3GhwJj2mkwinG05TuI1E"

# Hourly data is a lagged, rolling window (roughly the previous ~2 weeks). Look
# back this many days each sync; already-captured days are skipped.
HOURLY_LOOKBACK_DAYS = 45


def _load_env():
    path = os.path.join(ROOT, ".env")
    env = {}
    if os.path.exists(path):
        for line in open(path):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


ENV = _load_env()


def _cfg(key):
    return ENV.get(key) or os.environ.get(key)


def _load_state():
    if os.path.exists(STATE_PATH):
        return json.load(open(STATE_PATH))
    return {}


def _save_state(state):
    json.dump(state, open(STATE_PATH, "w"), indent=2)


CPF = _cfg("COPEL_CPF")
PASS = _cfg("COPEL_PASSWORD")


class Copel:
    def __init__(self):
        self._chave = None
        self._device_id = _cfg("DEVICE_ID")
        self._copel_id = _cfg("COPEL_ID")
        self._uc = _cfg("UC")

    def _headers(self, chave=None):
        h = {
            "authorization": BASIC,
            "x-api-key": X_API_KEY,
            "accept": "application/json",
            "content-type": "application/json; charset=utf-8",
            "accept-encoding": "identity",
            "user-agent": "Dart/3.13 (dart:io)",
            "origem": "MBF",
            "info-app-versao": "4.7.0",
            "info-so": "ios",
        }
        if chave:
            h["chave-acesso"] = chave
        return h

    def _call(self, method, url, body=None, chave=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, headers=self._headers(chave), method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")

    def _register(self, device_id):
        """Register a device and return its copelId. A synthetic (random)
        deviceId registers fine without a push token; the returned copelId is
        paired with it and used to authenticate the account."""
        _, body = self._call(
            "POST",
            f"{BASE_WWW}/app/v3/dispositivo/registrar",
            {"deviceId": device_id, "so": "I", "notificacao": False, "token": ""},
        )
        data = json.loads(body)
        if not data.get("copelId"):
            raise SystemExit(f"device registration failed: {body[:200]}")
        return data["copelId"]

    @property
    def device_id(self):
        """A device id registered to Copel. Taken from .env, else a persisted
        synthetic one, else generated once and saved to .copel_state.json."""
        if self._device_id:
            return self._device_id
        state = _load_state()
        if state.get("device_id"):
            self._device_id = state["device_id"]
            self._copel_id = self._copel_id or state.get("copel_id")
            return self._device_id
        device_id = secrets.token_hex(32)
        copel_id = self._register(device_id)
        self._device_id, self._copel_id = device_id, copel_id
        _save_state({"device_id": device_id, "copel_id": copel_id})
        return device_id

    @property
    def copel_id(self):
        """Account/device id paired with device_id (returned by registration)."""
        if not self._copel_id:
            self._copel_id = self._register(self.device_id)
        return self._copel_id

    def login(self):
        """Mint a fresh chave-acesso from CPF + password."""
        if not (CPF and PASS):
            raise SystemExit("Set COPEL_CPF and COPEL_PASSWORD in .env")
        status, body = self._call(
            "POST",
            f"{BASE_AUTH}/auth/authorize",
            {"documento": CPF, "copelId": self.copel_id, "deviceId": self.device_id, "senha": PASS},
        )
        data = json.loads(body)
        if status != 200 or not data.get("chaveAcesso"):
            raise SystemExit(f"login failed ({status}): {body[:200]}")
        self._chave = data["chaveAcesso"]
        return data

    @property
    def chave(self):
        if not self._chave:
            self.login()
        return self._chave

    def ucs(self):
        _, body = self._call("GET", f"{BASE_WWW}/uc/v3/listar", chave=self.chave)
        return json.loads(body).get("listaUcs", [])

    def uc(self):
        """Consumer unit. From .env if set, else the first UC on the account."""
        if not self._uc:
            self._uc = self.ucs()[0]["numUC"]
        return self._uc

    def all_ucs(self):
        """The UC from .env if set, else every UC on the account."""
        return [self._uc] if self._uc else [u["numUC"] for u in self.ucs()]

    def anos(self, uc):
        _, body = self._call("GET", f"{BASE_API}/grafico-consumo/anos-filtro?uc={uc}", chave=self.chave)
        return json.loads(body)

    def consumo_ano(self, uc, ano):
        """Monthly consumption for one year."""
        _, body = self._call(
            "GET",
            f"{BASE_API}/grafico-consumo/uc/{uc}?anoReferencia={ano}",
            chave=self.chave,
        )
        return json.loads(body).get("dadosConsumo", [])

    def consumo_diario(self, uc):
        """Per-day kWh for the current billing cycle. Returns a list of
        {"data": "DD/MM/YYYY", "consumo": kWh}. Run regularly to accumulate a
        full daily history (the endpoint only exposes the open cycle)."""
        _, body = self._call(
            "GET",
            f"{BASE_WWW}/v2/smart/consumo/mensal/{uc}/atual/listar",
            chave=self.chave,
        )
        return json.loads(body).get("consumos", [])

    def consumo_hora(self, uc, day, month, year):
        """Per-hour kWh for one day: [{"hora": "HH:00:00", "consumo": kWh}].
        Date parts are non-zero-padded. Note: many meters report daily totals
        only, so every hour may come back as 0."""
        _, body = self._call(
            "GET",
            f"{BASE_WWW}/v2/smart/consumo/diario/{uc}/data/{int(day)}/{int(month)}/{int(year)}/listar",
            chave=self.chave,
        )
        return json.loads(body).get("consumos", [])

    def consumo_history(self, uc):
        rows = []
        for ano in self.anos(uc):
            rows.extend(self.consumo_ano(uc, ano))
        rows.sort(key=lambda m: m["mesReferencia"].split("/")[::-1])
        return rows

    def faturas(self):
        _, body = self._call("GET", f"{BASE_WWW}/fatura/v3/documento/{CPF}/listar", chave=self.chave)
        return json.loads(body)


# --- SQLite persistence -----------------------------------------------------

def db_connect():
    con = sqlite3.connect(DB_PATH)
    con.execute("""
        CREATE TABLE IF NOT EXISTS consumo (
            uc              TEXT NOT NULL,
            mes_referencia  TEXT NOT NULL,        -- MM/YYYY
            ano             INTEGER NOT NULL,
            mes             INTEGER NOT NULL,
            consumo_kwh     REAL,
            valor_fatura    TEXT,
            data_inicio     TEXT,
            data_fim        TEXT,
            dias            INTEGER,               -- length of consumoDia (daily breakdown)
            raw_json        TEXT,                  -- full month object, preserves consumoDia
            updated_at      TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (uc, mes_referencia)
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS consumo_dia (
            uc          TEXT NOT NULL,
            data        TEXT NOT NULL,             -- ISO YYYY-MM-DD
            consumo_kwh REAL,
            updated_at  TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (uc, data)
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS consumo_hora (
            uc          TEXT NOT NULL,
            data        TEXT NOT NULL,             -- ISO YYYY-MM-DD
            hora        TEXT NOT NULL,             -- HH:00:00
            consumo_kwh REAL,
            updated_at  TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (uc, data, hora)
        )
    """)
    con.commit()
    return con


def _mes_ano(mes_referencia):
    mes, ano = mes_referencia.split("/")
    return int(mes), int(ano)


def _iso(ddmmyyyy):
    d, m, y = ddmmyyyy.split("/")
    return f"{y}-{m}-{d}"


def sync(c, con):
    """Upsert monthly rows for every UC (re-fetching only the latest stored
    year plus newer years), and upsert the current cycle's daily rows."""
    ucs = c.all_ucs()
    inserted = updated = day_ins = day_upd = hour_days = 0
    for uc in ucs:
        row = con.execute("SELECT MAX(ano) FROM consumo WHERE uc = ?", (uc,)).fetchone()
        max_year = row[0]
        anos = c.anos(uc)
        to_fetch = [a for a in anos if max_year is None or int(a) >= max_year]
        for ano in to_fetch:
            for m in c.consumo_ano(uc, ano):
                mes, year = _mes_ano(m["mesReferencia"])
                existing = con.execute(
                    "SELECT raw_json FROM consumo WHERE uc = ? AND mes_referencia = ?",
                    (uc, m["mesReferencia"]),
                ).fetchone()
                raw = json.dumps(m, ensure_ascii=False)
                if existing is None:
                    inserted += 1
                elif existing[0] != raw:
                    updated += 1
                else:
                    continue
                con.execute("""
                    INSERT INTO consumo (uc, mes_referencia, ano, mes, consumo_kwh,
                                         valor_fatura, data_inicio, data_fim, dias,
                                         raw_json, updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?, datetime('now'))
                    ON CONFLICT(uc, mes_referencia) DO UPDATE SET
                        consumo_kwh=excluded.consumo_kwh,
                        valor_fatura=excluded.valor_fatura,
                        data_inicio=excluded.data_inicio,
                        data_fim=excluded.data_fim,
                        dias=excluded.dias,
                        raw_json=excluded.raw_json,
                        updated_at=datetime('now')
                """, (uc, m["mesReferencia"], year, mes, m.get("consumoTotalMes"),
                      m.get("valorFatura"), m.get("dataInicioFaturamento"),
                      m.get("dataFimFaturamento"), len(m.get("consumoDia", [])), raw))

        # daily consumption for the current cycle
        for d in c.consumo_diario(uc):
            iso = _iso(d["data"])
            kwh = d.get("consumo")
            existing = con.execute(
                "SELECT consumo_kwh FROM consumo_dia WHERE uc = ? AND data = ?", (uc, iso)
            ).fetchone()
            if existing is None:
                day_ins += 1
            elif existing[0] != kwh:
                day_upd += 1
            else:
                continue
            con.execute("""
                INSERT INTO consumo_dia (uc, data, consumo_kwh, updated_at)
                VALUES (?,?,?, datetime('now'))
                ON CONFLICT(uc, data) DO UPDATE SET
                    consumo_kwh=excluded.consumo_kwh, updated_at=datetime('now')
            """, (uc, iso, kwh))

        # hourly consumption for the lagged rolling window
        today = datetime.date.today()
        for i in range(1, HOURLY_LOOKBACK_DAYS + 1):
            dt = today - datetime.timedelta(days=i)
            iso = dt.isoformat()
            if con.execute("SELECT 1 FROM consumo_hora WHERE uc = ? AND data = ? LIMIT 1",
                           (uc, iso)).fetchone():
                continue  # already captured
            hours = c.consumo_hora(uc, dt.day, dt.month, dt.year)
            if not any(r.get("consumo", 0) for r in hours):
                continue  # not available yet (recent lag) or no hourly resolution
            for r in hours:
                con.execute("""
                    INSERT INTO consumo_hora (uc, data, hora, consumo_kwh, updated_at)
                    VALUES (?,?,?,?, datetime('now'))
                    ON CONFLICT(uc, data, hora) DO UPDATE SET
                        consumo_kwh=excluded.consumo_kwh, updated_at=datetime('now')
                """, (uc, iso, r["hora"], r.get("consumo")))
            hour_days += 1
        con.commit()
    return ucs, (inserted, updated), (day_ins, day_upd), hour_days


def cmd_sync(c):
    con = db_connect()
    ucs, (m_ins, m_upd), (d_ins, d_upd), h_days = sync(c, con)
    months = con.execute("SELECT COUNT(*) FROM consumo").fetchone()[0]
    days = con.execute("SELECT COUNT(*) FROM consumo_dia").fetchone()[0]
    last_day = con.execute("SELECT MAX(data) FROM consumo_dia").fetchone()[0]
    hours = con.execute("SELECT COUNT(*) FROM consumo_hora").fetchone()[0]
    hour_days = con.execute("SELECT COUNT(DISTINCT data) FROM consumo_hora").fetchone()[0]
    con.close()
    print(f"synced UCs: {', '.join(ucs)}")
    print(f"monthly: +{m_ins} new, {m_upd} updated ({months} total)")
    print(f"daily:   +{d_ins} new, {d_upd} updated ({days} total, latest {last_day})")
    print(f"hourly:  +{h_days} new days ({hours} hours over {hour_days} days)")
    print(f"db: {DB_PATH}")


def cmd_consumo(c):
    for i, uc in enumerate(c.all_ucs()):
        rows = c.consumo_history(uc)
        print(f"{chr(10) if i else ''}UC {uc} - monthly consumption\n")
        print(f"{'month':>8}  {'kWh':>7}  {'invoice':>12}  {'days'}")
        for m in rows:
            print(f"{m['mesReferencia']:>8}  {m['consumoTotalMes']:>7.0f}  "
                  f"{m.get('valorFatura', ''):>12}  {len(m.get('consumoDia', []))}")


def cmd_json(c):
    out = [{"uc": uc, "consumo": c.consumo_history(uc)} for uc in c.all_ucs()]
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_csv(c):
    w = csv.writer(sys.stdout)
    w.writerow(["uc", "mesReferencia", "consumoTotalMes_kWh", "valorFatura",
                "dataInicioFaturamento", "dataFimFaturamento"])
    for uc in c.all_ucs():
        for m in c.consumo_history(uc):
            w.writerow([uc, m["mesReferencia"], m["consumoTotalMes"], m.get("valorFatura", ""),
                        m.get("dataInicioFaturamento", ""), m.get("dataFimFaturamento", "")])


def cmd_faturas(c):
    print(json.dumps(c.faturas(), ensure_ascii=False, indent=2))


def _db_ucs(con, uc=None):
    """UCs present in the db, or just `uc` when given (e.g. UC from .env)."""
    if uc:
        return [uc]
    return [r[0] for r in con.execute(
        "SELECT uc FROM consumo UNION SELECT uc FROM consumo_dia "
        "UNION SELECT uc FROM consumo_hora ORDER BY uc")]


def cmd_dia(c):
    con = db_connect()
    per_uc = [(uc, con.execute("SELECT data, consumo_kwh FROM consumo_dia WHERE uc = ? ORDER BY data",
                               (uc,)).fetchall()) for uc in _db_ucs(con, c._uc)]
    con.close()
    per_uc = [(uc, rows) for uc, rows in per_uc if rows]
    if not per_uc:
        print("no daily data yet - run 'sync' first")
        return
    for i, (uc, rows) in enumerate(per_uc):
        print(f"{chr(10) if i else ''}UC {uc}\n")
        print(f"{'date':>12}  {'kWh':>5}")
        for data, kwh in rows:
            print(f"{data:>12}  {kwh:>5}")
        print(f"\n{len(rows)} days, {sum(k for _, k in rows):.0f} kWh total")


def cmd_hora(c):
    arg = sys.argv[2] if len(sys.argv) > 2 else None
    if arg:
        d, m, y = (int(x) for x in arg.split("/"))
    else:
        yd = datetime.date.today() - datetime.timedelta(days=1)
        d, m, y = yd.day, yd.month, yd.year
    iso = f"{y:04d}-{m:02d}-{d:02d}"
    for i, uc in enumerate(c.all_ucs()):
        rows = c.consumo_hora(uc, d, m, y)
        print(f"{chr(10) if i else ''}UC {uc} - hourly {d:02d}/{m:02d}/{y}\n")
        for r in rows:
            print(f"  {r['hora'][:5]}  {r['consumo']:>6}")
        total = sum(r["consumo"] for r in rows)
        print(f"\ntotal {total:.2f} kWh")
        if total > 0:  # only store days that actually have hourly data
            con = db_connect()
            for r in rows:
                con.execute("""
                    INSERT INTO consumo_hora (uc, data, hora, consumo_kwh, updated_at)
                    VALUES (?,?,?,?, datetime('now'))
                    ON CONFLICT(uc, data, hora) DO UPDATE SET
                        consumo_kwh=excluded.consumo_kwh, updated_at=datetime('now')
                """, (uc, iso, r["hora"], r["consumo"]))
            con.commit()
            con.close()
            print(f"stored in {DB_PATH}")
        else:
            print("(all zeros - not stored; this meter has no hourly resolution)")


def _brl(s):
    """'R$ 1.204,58' -> 1204.58"""
    if not s:
        return None
    x = s.replace("R$", "").strip().replace(".", "").replace(",", ".")
    try:
        return round(float(x), 2)
    except ValueError:
        return None


REPORT_HTML = r"""<!doctype html>
<html lang="pt-br"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Copel - consumption report</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4"></script>
<style>
  :root { color-scheme: light dark; }
  body { font: 15px/1.5 system-ui, sans-serif; margin: 0; background: #0b0f14; color: #e5e7eb; }
  header { padding: 24px; border-bottom: 1px solid #1f2937; }
  h1 { margin: 0; font-size: 20px; }
  #sub { color: #9ca3af; font-size: 13px; margin-top: 4px; }
  main { max-width: 1000px; margin: 0 auto; padding: 24px; }
  section { margin: 28px 0; }
  h2 { font-size: 16px; border-left: 3px solid #3b82f6; padding-left: 8px; }
  .cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; }
  .card { background: #111827; border: 1px solid #1f2937; border-radius: 10px; padding: 14px; }
  .card .k { color: #9ca3af; font-size: 12px; }
  .card .v { font-size: 20px; font-weight: 600; margin-top: 4px; }
  .chart { position: relative; height: 340px; background: #111827; border: 1px solid #1f2937;
           border-radius: 10px; padding: 10px; }
  ul#insights { padding-left: 18px; } ul#insights li { margin: 6px 0; }
  .note { color: #9ca3af; font-size: 13px; }
  #uc-pick { margin-top: 10px; font-size: 13px; color: #9ca3af; }
  #uc-pick select { font: inherit; color: #e5e7eb; background: #111827; border: 1px solid #1f2937;
                    border-radius: 6px; padding: 4px 8px; margin-left: 6px; }
</style></head><body>
<header><h1>Copel &mdash; energy consumption</h1><div id="sub"></div>
  <label id="uc-pick" hidden>Consumer unit (UC)<select id="uc"></select></label></header>
<main>
  <section id="cards" class="cards"></section>
  <section><h2>Insights</h2><ul id="insights"></ul></section>
  <section><h2>Monthly usage &amp; cost</h2><div class="chart"><canvas id="monthly"></canvas></div></section>
  <section><h2>Daily usage (current cycle)</h2><div class="chart"><canvas id="daily"></canvas></div></section>
  <section id="hourly-section"><h2>Hourly usage</h2>
    <div class="chart"><canvas id="hprofile"></canvas></div>
    <div class="chart" style="margin-top:12px"><canvas id="hseries"></canvas></div></section>
  <section id="disc-section"><h2>Daily vs hourly (discrepancy)</h2>
    <p class="note">Billed daily total vs the sum of the hourly feed for the same day.</p>
    <div class="chart"><canvas id="disc"></canvas></div></section>
</main>
<script>
const DATA = __PAYLOAD__;
const $ = id => document.getElementById(id);
const el = (t, c, h) => { const e = document.createElement(t); if (c) e.className = c; if (h != null) e.innerHTML = h; return e; };
const base = { responsive: true, maintainAspectRatio: false };
let charts = [];
const chart = (id, cfg) => charts.push(new Chart($(id), cfg));

function render(U) {
  charts.forEach(ch => ch.destroy()); charts = [];
  document.querySelectorAll("p.note.dyn").forEach(n => n.remove());
  $("cards").replaceChildren(); $("insights").replaceChildren();
  $("sub").textContent = "UC " + U.uc + " · generated " + DATA.generated;
  U.summary.forEach(c => { const d = el("div", "card"); d.appendChild(el("div", "k", c.label)); d.appendChild(el("div", "v", c.value)); $("cards").appendChild(d); });
  U.insights.forEach(t => $("insights").appendChild(el("li", null, t)));
  chart("monthly", { data: { labels: U.monthly.map(m => m.label), datasets: [
    { type: "bar", label: "kWh", data: U.monthly.map(m => m.kwh), backgroundColor: "#3b82f6", yAxisID: "y" },
    { type: "line", label: "R$", data: U.monthly.map(m => m.cost), borderColor: "#ef4444", yAxisID: "y1" } ] },
    options: { ...base, scales: { y: { position: "left", title: { display: true, text: "kWh" } },
    y1: { position: "right", grid: { drawOnChartArea: false }, title: { display: true, text: "R$" } } } } });
  chart("daily", { type: "bar", data: { labels: U.daily.map(d => d.data),
    datasets: [{ label: "kWh/day", data: U.daily.map(d => d.kwh), backgroundColor: "#10b981" }] }, options: base });
  if (U.hourlyProfile.some(v => v > 0)) {
    chart("hprofile", { type: "bar", data: { labels: [...Array(24).keys()].map(h => h + "h"),
      datasets: [{ label: "avg kWh by hour of day", data: U.hourlyProfile, backgroundColor: "#8b5cf6" }] }, options: base });
    chart("hseries", { type: "line", data: { labels: U.hourlySeries.map(p => p.t),
      datasets: [{ label: "kWh", data: U.hourlySeries.map(p => p.kwh), borderColor: "#8b5cf6", pointRadius: 0, borderWidth: 1 }] },
      options: { ...base, scales: { x: { ticks: { maxTicksLimit: 12 } } } } });
  } else { $("hourly-section").appendChild(el("p", "note dyn", "No hourly data stored yet - run sync a few times.")); }
  if (U.discrepancy.length) {
    chart("disc", { type: "bar", data: { labels: U.discrepancy.map(d => d.data), datasets: [
      { label: "daily (billed)", data: U.discrepancy.map(d => d.daily), backgroundColor: "#10b981" },
      { label: "hourly sum", data: U.discrepancy.map(d => d.hourly), backgroundColor: "#8b5cf6" } ] }, options: base });
  } else { $("disc-section").appendChild(el("p", "note dyn", "No overlapping daily+hourly days yet.")); }
}

const pick = $("uc");
DATA.ucs.forEach(u => pick.appendChild(new Option(u.uc, u.uc)));
$("uc-pick").hidden = DATA.ucs.length < 2;
const byUc = uc => DATA.ucs.find(u => u.uc === uc);
const fromHash = () => byUc(new URLSearchParams(location.hash.slice(1)).get("uc"));
const show = U => { pick.value = U.uc; render(U); };
pick.addEventListener("change", () => { location.hash = "uc=" + pick.value; });
window.addEventListener("hashchange", () => { const U = fromHash(); if (U) show(U); });
show(fromHash() || DATA.ucs[0]);
</script></body></html>"""


def _report_uc(con, uc):
    """Charts, insights and summary cards for one UC."""
    monthly = [{"label": r[0], "ano": r[1], "mes": r[2], "kwh": r[3], "cost": _brl(r[4])}
               for r in con.execute("SELECT mes_referencia, ano, mes, consumo_kwh, valor_fatura "
                                     "FROM consumo WHERE uc = ? ORDER BY ano, mes", (uc,))]
    daily = [{"data": r[0], "kwh": r[1]} for r in
             con.execute("SELECT data, consumo_kwh FROM consumo_dia WHERE uc = ? ORDER BY data", (uc,))]
    hourly_rows = con.execute("SELECT data, hora, consumo_kwh FROM consumo_hora "
                              "WHERE uc = ? ORDER BY data, hora", (uc,)).fetchall()
    hsum = {r[0]: round(r[1], 2) for r in
            con.execute("SELECT data, SUM(consumo_kwh) FROM consumo_hora WHERE uc = ? GROUP BY data", (uc,))}

    prof, cnt = [0.0] * 24, [0] * 24
    for _, hora, k in hourly_rows:
        h = int(hora[:2])
        prof[h] += k or 0
        cnt[h] += 1
    hourly_profile = [round(prof[i] / cnt[i], 3) if cnt[i] else 0 for i in range(24)]
    hourly_series = [{"t": f"{d} {hora[:5]}", "kwh": k} for d, hora, k in hourly_rows]
    disc = [{"data": d["data"], "daily": d["kwh"], "hourly": hsum[d["data"]]}
            for d in daily if d["data"] in hsum]

    insights = []
    if monthly:
        peak = max(monthly, key=lambda m: m["kwh"] or 0)
        insights.append(f"Highest monthly use: {peak['label']} at {peak['kwh']:.0f} kWh.")
        withcost = [m for m in monthly if m["cost"]]
        if withcost:
            exp = max(withcost, key=lambda m: m["cost"])
            insights.append(f"Most expensive invoice: {exp['label']} at R$ {exp['cost']:.2f}.")
            tk = sum(m["kwh"] for m in withcost)
            tc = sum(m["cost"] for m in withcost)
            if tk:
                insights.append(f"Average cost: R$ {tc / tk:.3f}/kWh across {len(withcost)} months.")
        bymo = {}
        for m in monthly:
            bymo.setdefault(m["mes"], {})[m["ano"]] = m["kwh"]
        yrs = sorted({m["ano"] for m in monthly})
        if len(yrs) >= 2:
            a, b = yrs[-2], yrs[-1]
            pairs = [(bymo[k][a], bymo[k][b]) for k in bymo if a in bymo[k] and b in bymo[k]]
            pa = sum(x for x, _ in pairs)
            if pa:
                insights.append(f"{b} vs {a} (same {len(pairs)} months): "
                                f"{(sum(y for _, y in pairs) - pa) / pa * 100:+.1f}% consumption.")
    if daily:
        pd = max(daily, key=lambda d: d["kwh"] or 0)
        insights.append(f"Peak day: {pd['data']} at {pd['kwh']:.0f} kWh.")
    if hourly_rows:
        ph = max(hourly_rows, key=lambda r: r[2] or 0)
        insights.append(f"Peak hour: {ph[0]} {ph[1][:5]} at {ph[2]:.2f} kWh.")
    if disc:
        ratios = [d["hourly"] / d["daily"] for d in disc if d["daily"]]
        if ratios:
            insights.append(f"On {len(disc)} overlapping days, the hourly feed sums to only "
                            f"~{sum(ratios) / len(ratios) * 100:.0f}% of the billed daily totals "
                            f"- treat hourly as relative shape, not billed kWh.")

    summary = []
    if monthly:
        summary.append({"label": "Period", "value": f"{monthly[0]['label']} - {monthly[-1]['label']}"})
        summary.append({"label": "Avg / month", "value": f"{sum(m['kwh'] for m in monthly) / len(monthly):.0f} kWh"})
        last = monthly[-1]
        summary.append({"label": "Last month",
                        "value": f"{last['kwh']:.0f} kWh" + (f" \u00b7 R$ {last['cost']:.2f}" if last["cost"] else "")})
    if daily:
        summary.append({"label": "Daily days", "value": str(len(daily))})
    if hsum:
        summary.append({"label": "Hourly days", "value": str(len(hsum))})

    return {
        "uc": uc,
        "monthly": monthly, "daily": daily, "hourlyProfile": hourly_profile,
        "hourlySeries": hourly_series, "discrepancy": disc,
        "insights": insights, "summary": summary,
    }


def cmd_report(c):
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(ROOT, "copel-report.html")
    con = db_connect()
    ucs = [_report_uc(con, uc) for uc in _db_ucs(con, c._uc)]
    con.close()
    ucs = [u for u in ucs if u["monthly"] or u["daily"] or u["hourlySeries"]]
    if not ucs:
        print("no data yet - run 'sync' first")
        return
    payload = {
        "generated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "ucs": ucs,
    }
    html = REPORT_HTML.replace("__PAYLOAD__", json.dumps(payload, ensure_ascii=False))
    with open(out, "w") as f:
        f.write(html)
    print(f"wrote {out}")
    for u in ucs:
        print(f"  UC {u['uc']}: {len(u['monthly'])} months, {len(u['daily'])} days, "
              f"{len({p['t'][:10] for p in u['hourlySeries']})} hourly days")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "sync"
    c = Copel()
    {"sync": cmd_sync, "dia": cmd_dia, "hora": cmd_hora, "report": cmd_report,
     "consumo": cmd_consumo, "json": cmd_json, "csv": cmd_csv,
     "faturas": cmd_faturas}.get(cmd, cmd_sync)(c)
