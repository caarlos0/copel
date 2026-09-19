#!/usr/bin/env python3
"""Unofficial Copel client.

Mints a session from CPF + password and reads consumption data directly from
Copel's API. Certificate pinning lives in the app, not the server, so a plain
HTTPS client works.

Secrets:
  config.json  static app values + this account's copelId/deviceId (gitignored)
  .env         CPF and PASS (gitignored)

Usage:
  python3 copel.py sync           incremental update of copel.sqlite (default)
  python3 copel.py consumo        monthly consumption history from the API (table)
  python3 copel.py json           full history as JSON (for dashboards)
  python3 copel.py faturas        invoices
  python3 copel.py csv > out.csv  monthly history as CSV
"""

import csv
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(ROOT, "copel.sqlite")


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


CFG = json.load(open(os.path.join(ROOT, "config.json")))
ENV = _load_env()
CPF = ENV.get("CPF") or os.environ.get("CPF")
PASS = ENV.get("PASS") or os.environ.get("PASS")


class Copel:
    def __init__(self):
        self._chave = None

    def _headers(self, chave=None):
        h = {
            "authorization": CFG["basic"],
            "x-api-key": CFG["x_api_key"],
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

    def login(self):
        """Mint a fresh chave-acesso from CPF + password."""
        if not (CPF and PASS):
            raise SystemExit("Set CPF and PASS in .env")
        status, body = self._call(
            "POST",
            f"{CFG['base_auth']}/auth/authorize",
            {"documento": CPF, "copelId": CFG["copel_id"], "deviceId": CFG["device_id"], "senha": PASS},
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
        _, body = self._call("GET", f"{CFG['base_www']}/uc/v3/listar", chave=self.chave)
        return json.loads(body).get("listaUcs", [])

    def anos(self, uc):
        _, body = self._call("GET", f"{CFG['base_api']}/grafico-consumo/anos-filtro?uc={uc}", chave=self.chave)
        return json.loads(body)

    def consumo_ano(self, uc, ano):
        """Monthly consumption for one year. Each item may carry a daily
        breakdown in consumoDia (empty unless the UC is in the REI GCP program)."""
        _, body = self._call(
            "GET",
            f"{CFG['base_api']}/grafico-consumo/uc/{uc}?anoReferencia={ano}",
            chave=self.chave,
        )
        return json.loads(body).get("dadosConsumo", [])

    def consumo_history(self, uc):
        rows = []
        for ano in self.anos(uc):
            rows.extend(self.consumo_ano(uc, ano))
        rows.sort(key=lambda m: m["mesReferencia"].split("/")[::-1])
        return rows

    def faturas(self):
        _, body = self._call("GET", f"{CFG['base_www']}/fatura/v3/documento/{CPF}/listar", chave=self.chave)
        return json.loads(body)


def _default_uc(c):
    uc = CFG.get("uc")
    if uc:
        return uc
    ucs = c.ucs()
    return ucs[0]["numUC"]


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
    con.commit()
    return con


def _mes_ano(mes_referencia):
    mes, ano = mes_referencia.split("/")
    return int(mes), int(ano)


def sync(c, con):
    """Upsert monthly rows for every UC. Re-fetches only the latest stored
    year (to catch new/updated months) plus any newer year; older complete
    years are left untouched."""
    ucs = [_default_uc(c)] if CFG.get("uc") else [u["numUC"] for u in c.ucs()]
    inserted = updated = 0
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
        con.commit()
    return ucs, inserted, updated


def cmd_sync(c):
    con = db_connect()
    ucs, inserted, updated = sync(c, con)
    total = con.execute("SELECT COUNT(*) FROM consumo").fetchone()[0]
    latest = con.execute("SELECT MAX(ano || '-' || substr('0'||mes,-2)) FROM consumo").fetchone()[0]
    con.close()
    print(f"synced UCs: {', '.join(ucs)}")
    print(f"new months: {inserted}, updated: {updated}, total in db: {total}")
    print(f"latest month stored: {latest}")
    print(f"db: {DB_PATH}")


def cmd_consumo(c):
    uc = _default_uc(c)
    rows = c.consumo_history(uc)
    print(f"UC {uc} - monthly consumption\n")
    print(f"{'month':>8}  {'kWh':>7}  {'invoice':>12}  {'days'}")
    for m in rows:
        print(f"{m['mesReferencia']:>8}  {m['consumoTotalMes']:>7.0f}  "
              f"{m.get('valorFatura', ''):>12}  {len(m.get('consumoDia', []))}")


def cmd_json(c):
    uc = _default_uc(c)
    print(json.dumps({"uc": uc, "consumo": c.consumo_history(uc)}, ensure_ascii=False, indent=2))


def cmd_csv(c):
    uc = _default_uc(c)
    w = csv.writer(sys.stdout)
    w.writerow(["mesReferencia", "consumoTotalMes_kWh", "valorFatura",
                "dataInicioFaturamento", "dataFimFaturamento"])
    for m in c.consumo_history(uc):
        w.writerow([m["mesReferencia"], m["consumoTotalMes"], m.get("valorFatura", ""),
                    m.get("dataInicioFaturamento", ""), m.get("dataFimFaturamento", "")])


def cmd_faturas(c):
    print(json.dumps(c.faturas(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "sync"
    c = Copel()
    {"sync": cmd_sync, "consumo": cmd_consumo, "json": cmd_json,
     "csv": cmd_csv, "faturas": cmd_faturas}.get(cmd, cmd_sync)(c)
