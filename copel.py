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
    ucs = [c.uc()] if c._uc else [u["numUC"] for u in c.ucs()]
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
    uc = c.uc()
    rows = c.consumo_history(uc)
    print(f"UC {uc} - monthly consumption\n")
    print(f"{'month':>8}  {'kWh':>7}  {'invoice':>12}  {'days'}")
    for m in rows:
        print(f"{m['mesReferencia']:>8}  {m['consumoTotalMes']:>7.0f}  "
              f"{m.get('valorFatura', ''):>12}  {len(m.get('consumoDia', []))}")


def cmd_json(c):
    uc = c.uc()
    print(json.dumps({"uc": uc, "consumo": c.consumo_history(uc)}, ensure_ascii=False, indent=2))


def cmd_csv(c):
    uc = c.uc()
    w = csv.writer(sys.stdout)
    w.writerow(["mesReferencia", "consumoTotalMes_kWh", "valorFatura",
                "dataInicioFaturamento", "dataFimFaturamento"])
    for m in c.consumo_history(uc):
        w.writerow([m["mesReferencia"], m["consumoTotalMes"], m.get("valorFatura", ""),
                    m.get("dataInicioFaturamento", ""), m.get("dataFimFaturamento", "")])


def cmd_faturas(c):
    print(json.dumps(c.faturas(), ensure_ascii=False, indent=2))


def cmd_dia(c):
    con = db_connect()
    rows = con.execute(
        "SELECT data, consumo_kwh FROM consumo_dia ORDER BY data"
    ).fetchall()
    con.close()
    if not rows:
        print("no daily data yet - run 'sync' first")
        return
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
    uc = c.uc()
    rows = c.consumo_hora(uc, d, m, y)
    iso = f"{y:04d}-{m:02d}-{d:02d}"
    print(f"UC {uc} - hourly {d:02d}/{m:02d}/{y}\n")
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


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "sync"
    c = Copel()
    {"sync": cmd_sync, "dia": cmd_dia, "hora": cmd_hora, "consumo": cmd_consumo,
     "json": cmd_json, "csv": cmd_csv, "faturas": cmd_faturas}.get(cmd, cmd_sync)(c)
