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
  python3 copel.py sync           incremental update of copel.db (default)
  python3 copel.py report [file]  HTML report with charts (needs a CDN to view)
  python3 copel.py dia            daily kWh stored in the db (table)
  python3 copel.py hora [D/M/Y]   hourly kWh for a day (default: yesterday)
  python3 copel.py consumo        monthly consumption history from the API (table)
  python3 copel.py json           monthly history as JSON, one entry per UC
  python3 copel.py faturas        invoices
  python3 copel.py csv > out.csv  monthly history as CSV, with a leading uc column
"""

import calendar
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
DB_PATH = os.path.join(ROOT, "copel.db")
STATE_PATH = os.path.join(ROOT, ".copel_state.json")

# Static values shared by every install of the Copel app (v4.7.0), extracted
# from the public APK and its Firebase Remote Config. Not account secrets.
BASE_WWW = "https://www.copel.com/mblweb/ws/rest"
BASE_API = "https://api.copel.com/appcopel/dis/mbl/mbl-rei-api"
BASE_AUTH = "https://api.copel.com/appcopel/hol/pcm/pcm-auth-api"
BASIC = "Basic bWJsYXBwMjU6QHI0KmEmVTNDTGN1TG8="
X_API_KEY = "maN6gxYo1PKnJYR1T5wMc1KJ3AHS3GhwJj2mkwinG05TuI1E"

# Hourly data is a lagged, rolling window (roughly the previous ~2 weeks). Look
# back this many days each sync -- enough to cover the window and its lag, since
# a day that falls out of it never returns data no matter how often it is asked.
# Already-captured days are skipped.
HOURLY_LOOKBACK_DAYS = 21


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
    """Persisted device pair. An unreadable or truncated file is treated as
    absent, so a bad write cannot leave every command failing on startup."""
    try:
        with open(STATE_PATH) as f:
            state = json.load(f)
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _save_state(state):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, STATE_PATH)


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

    def _json(self, method, url, body=None, chave=None):
        """Call and decode JSON, failing loudly on a non-2xx status. Without
        this every caller would read an error body as empty data and a failed
        sync would look like a successful one."""
        status, body = self._call(method, url, body, chave)
        if not 200 <= status < 300:
            raise SystemExit(f"{method} {url} falhou ({status}): {body[:200]}")
        return json.loads(body)

    def _register(self, device_id):
        """Register a device and return its copelId. A synthetic (random)
        deviceId registers fine without a push token; the returned copelId is
        paired with it and used to authenticate the account."""
        data = self._json(
            "POST",
            f"{BASE_WWW}/app/v3/dispositivo/registrar",
            {"deviceId": device_id, "so": "I", "notificacao": False, "token": ""},
        )
        if not data.get("copelId"):
            raise SystemExit(f"registro do dispositivo falhou: {json.dumps(data)[:200]}")
        return data["copelId"]

    @property
    def device_id(self):
        """A device id registered to Copel. Taken from .env, else the persisted
        synthetic one, else a freshly generated one (registered on first use)."""
        if not self._device_id:
            self._device_id = _load_state().get("device_id") or secrets.token_hex(32)
        return self._device_id

    @property
    def copel_id(self):
        """Account id paired with device_id. Reuses the persisted pair and
        registers only when there is none for this device; a login needs the
        copelId that device_id was registered with."""
        if not self._copel_id:
            state = _load_state()
            if state.get("device_id") == self.device_id:
                self._copel_id = state.get("copel_id")
        if not self._copel_id:
            self._copel_id = self._register(self.device_id)
            _save_state({"device_id": self.device_id, "copel_id": self._copel_id})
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
        return self._json("GET", f"{BASE_WWW}/uc/v3/listar", chave=self.chave).get("listaUcs", [])

    def all_ucs(self):
        """The UC from .env if set, else every UC on the account."""
        return [self._uc] if self._uc else [u["numUC"] for u in self.ucs()]

    def anos(self, uc):
        return self._json("GET", f"{BASE_API}/grafico-consumo/anos-filtro?uc={uc}", chave=self.chave)

    def consumo_ano(self, uc, ano):
        """Monthly consumption for one year."""
        return self._json(
            "GET",
            f"{BASE_API}/grafico-consumo/uc/{uc}?anoReferencia={ano}",
            chave=self.chave,
        ).get("dadosConsumo", [])

    def consumo_diario(self, uc):
        """Per-day kWh for the current billing cycle. Returns a list of
        {"data": "DD/MM/YYYY", "consumo": kWh}. Run regularly to accumulate a
        full daily history (the endpoint only exposes the open cycle)."""
        return self._json(
            "GET",
            f"{BASE_WWW}/v2/smart/consumo/mensal/{uc}/atual/listar",
            chave=self.chave,
        ).get("consumos", [])

    def consumo_hora(self, uc, day, month, year):
        """Per-hour kWh for one day: [{"hora": "HH:00:00", "consumo": kWh}].
        Date parts are non-zero-padded. Note: many meters report daily totals
        only, so every hour may come back as 0."""
        return self._json(
            "GET",
            f"{BASE_WWW}/v2/smart/consumo/diario/{uc}/data/{int(day)}/{int(month)}/{int(year)}/listar",
            chave=self.chave,
        ).get("consumos", [])

    def consumo_history(self, uc):
        rows = []
        for ano in self.anos(uc):
            rows.extend(self.consumo_ano(uc, ano))
        rows.sort(key=lambda m: m["mesReferencia"].split("/")[::-1])
        return rows

    def faturas(self):
        return self._json("GET", f"{BASE_WWW}/fatura/v3/documento/{CPF}/listar", chave=self.chave)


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


def _stored_ucs(c, con):
    """UCs to read the stored data of: the configured one, else every UC in the
    db. Stays offline so the db commands work without a login."""
    if c is not None and c._uc:
        return [c._uc]
    return [r[0] for r in con.execute("SELECT uc FROM consumo "
                                      "UNION SELECT uc FROM consumo_dia "
                                      "UNION SELECT uc FROM consumo_hora ORDER BY uc")]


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
    print(f"UCs sincronizadas: {', '.join(ucs)}")
    print(f"mensal:  +{m_ins} novos, {m_upd} atualizados ({months} no total)")
    print(f"diário:  +{d_ins} novos, {d_upd} atualizados ({days} no total, último {last_day})")
    print(f"horário: +{h_days} dias novos ({hours} horas em {hour_days} dias)")
    print(f"banco: {DB_PATH}")


def cmd_consumo(c):
    for i, uc in enumerate(c.all_ucs()):
        rows = c.consumo_history(uc)
        if i:
            print()
        print(f"UC {uc} - consumo mensal\n")
        print(f"{'mês':>8}  {'kWh':>7}  {'fatura':>12}  {'dias'}")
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


def cmd_dia(c):
    con = db_connect()
    per_uc = [(uc, con.execute("SELECT data, consumo_kwh FROM consumo_dia WHERE uc = ? ORDER BY data",
                               (uc,)).fetchall()) for uc in _stored_ucs(c, con)]
    con.close()
    per_uc = [(uc, rows) for uc, rows in per_uc if rows]
    if not per_uc:
        print("sem dados diários ainda - rode 'sync' primeiro")
        return
    for i, (uc, rows) in enumerate(per_uc):
        if i:
            print()
        print(f"UC {uc}\n")
        print(f"{'data':>12}  {'kWh':>5}")
        for data, kwh in rows:
            print(f"{_dmy(data):>12}  {kwh:>5}")
        print(f"\n{len(rows)} dias, {sum(k for _, k in rows):.0f} kWh no total")


def cmd_hora(c):
    arg = sys.argv[2] if len(sys.argv) > 2 else None
    if arg:
        try:
            d, m, y = (int(x) for x in arg.split("/"))
        except ValueError:
            raise SystemExit(f"data inválida: {arg} (use D/M/AAAA)")
    else:
        yd = datetime.date.today() - datetime.timedelta(days=1)
        d, m, y = yd.day, yd.month, yd.year
    iso = f"{y:04d}-{m:02d}-{d:02d}"
    stored = False
    for i, uc in enumerate(c.all_ucs()):
        rows = c.consumo_hora(uc, d, m, y)
        if i:
            print()
        print(f"UC {uc} - horário de {d:02d}/{m:02d}/{y}\n")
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
            stored = True
        else:
            print("(tudo zerado - não salvo; este medidor não tem resolução horária)")
    if stored:
        print(f"\nsalvo em {DB_PATH}")


def _brl(s):
    """'R$ 1.204,58' -> 1204.58"""
    if not s:
        return None
    x = s.replace("R$", "").strip().replace(".", "").replace(",", ".")
    try:
        return round(float(x), 2)
    except ValueError:
        return None


# --- analysis ---------------------------------------------------------------

MESES = ("jan", "fev", "mar", "abr", "mai", "jun",
         "jul", "ago", "set", "out", "nov", "dez")

# "finish the cycle N% below the previous one" - the goal turned into a daily
# allowance by _meta(). Override in .env with META_REDUCAO_PCT.
META_PCT = float(_cfg("META_REDUCAO_PCT") or 10)


def _n(x, dec=0):
    """1234.5 -> '1.234,5' (pt-BR)."""
    return f"{x:,.{dec}f}".translate(str.maketrans({",": ".", ".": ","}))


def _r(x, dec=2):
    return "R$ " + _n(x, dec)


def _rs(x, dec=2):
    return ("+" if x >= 0 else "-") + "R$ " + _n(abs(x), dec)


def _sp(x, dec=1):
    return ("+" if x >= 0 else "") + _n(x, dec) + "%"


def _date(iso):
    return datetime.date(*(int(v) for v in iso.split("-")))


def _dm(iso):
    y, m, d = iso.split("-")
    return f"{d}/{m}"


def _dmy(iso):
    y, m, d = iso.split("-")
    return f"{d}/{m}/{y}"


def _prox_mes(d):
    """Same day of the next month, clamped to the month's length."""
    m, y = (1, d.year + 1) if d.month == 12 else (d.month + 1, d.year)
    return datetime.date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def _quartis(vals):
    def med(a):
        k = len(a)
        return a[k // 2] if k % 2 else (a[k // 2 - 1] + a[k // 2]) / 2

    s = sorted(vals)
    n = len(s)
    return med(s[:n // 2]), med(s), med(s[(n + 1) // 2:])


def _variacao_conta(monthly):
    """Split the change in the last invoice into a consumption effect and an
    effective-cost-per-kWh effect. The two add up to the total change."""
    hist = [m for m in monthly if m["cost"] and m["kwh"]]
    if len(hist) < 2:
        return None
    a, b = hist[-2], hist[-1]
    pa, pb = a["cost"] / a["kwh"], b["cost"] / b["kwh"]
    total = b["cost"] - a["cost"]
    ef_consumo = (b["kwh"] - a["kwh"]) * pa
    ef_preco = (pb - pa) * b["kwh"]
    dominante = "consumo" if abs(ef_consumo) >= abs(ef_preco) else "custo por kWh"
    texto = (
        f"A fatura de {b['label']} {'subiu' if total >= 0 else 'caiu'} "
        f"{_r(abs(total))} ({_sp(total / a['cost'] * 100)}) em relação a {a['label']}. "
        f"O consumo ({_sp((b['kwh'] - a['kwh']) / a['kwh'] * 100)}, "
        f"{_n(b['kwh'] - a['kwh'])} kWh) responde por {_rs(ef_consumo)} e o custo "
        f"efetivo ({_n(pb, 3)} R$/kWh, {_sp((pb - pa) / pa * 100)}) por {_rs(ef_preco)} "
        f"— ou seja, o fator dominante foi o {dominante}."
    )
    notas = ["Custo efetivo = valor da fatura ÷ kWh do ciclo. Inclui impostos, "
             "bandeiras e demais encargos, portanto não é a tarifa."]
    if a["dias"] and b["dias"] and a["dias"] != b["dias"]:
        notas.append(
            f"Os ciclos têm durações diferentes ({a['dias']} e {b['dias']} dias). "
            f"Normalizado, o consumo foi de {_n(a['kwhDia'], 1)} para "
            f"{_n(b['kwhDia'], 1)} kWh/dia "
            f"({_sp((b['kwhDia'] - a['kwhDia']) / a['kwhDia'] * 100)})."
        )
    return {
        "titulo": f"Por que a conta mudou ({a['label']} → {b['label']})",
        "texto": texto, "notas": notas,
        "labels": ["Efeito consumo", "Efeito custo por kWh", "Variação total"],
        "valores": [round(ef_consumo, 2), round(ef_preco, 2), round(total, 2)],
        "destaque": (f"A conta {'subiu' if total >= 0 else 'caiu'} {_r(abs(total))} "
                     f"de {a['label']} para {b['label']}, puxada principalmente "
                     f"pelo {dominante}."),
    }


def _ano_anterior(monthly):
    """Same billing month, previous year, normalized to kWh/day."""
    atual = next((m for m in reversed(monthly) if m["kwhDia"]), None)
    if not atual:
        return None
    ant = next((m for m in monthly
                if m["ano"] == atual["ano"] - 1 and m["mes"] == atual["mes"] and m["kwhDia"]), None)
    if not ant:
        return None
    var = (atual["kwhDia"] - ant["kwhDia"]) / ant["kwhDia"] * 100
    texto = (f"No mesmo mês de {ant['ano']} o consumo foi de {_n(ant['kwhDia'], 1)} kWh/dia "
             f"contra {_n(atual['kwhDia'], 1)} kWh/dia agora ({_sp(var)}).")
    if ant["cost"] and atual["cost"]:
        pa, pb = ant["cost"] / ant["kwh"], atual["cost"] / atual["kwh"]
        texto += (f" O custo efetivo passou de {_n(pa, 3)} para {_n(pb, 3)} R$/kWh "
                  f"({_sp((pb - pa) / pa * 100)}).")
    return {"titulo": f"{atual['label']} contra o ano anterior", "texto": texto,
            "destaque": f"Contra {ant['label']}, o consumo diário está {_sp(var)}."}


def _ciclo_atual(monthly, daily):
    """Project the open cycle from the days already measured."""
    fechado = next((m for m in reversed(monthly) if m["fim"]), None)
    if not fechado or not daily:
        return None
    inicio = _date(fechado["fim"]) + datetime.timedelta(days=1)
    fim = _prox_mes(_date(fechado["fim"]))
    dias_ciclo = (fim - inicio).days + 1
    no_ciclo = [d for d in daily if inicio <= _date(d["data"]) <= fim and d["kwh"] is not None]
    if not no_ciclo:
        return None
    ultimo = _date(no_ciclo[-1]["data"])
    decorridos = (ultimo - inicio).days + 1
    medido = sum(d["kwh"] for d in no_ciclo)
    media = medido / len(no_ciclo)
    sem_medicao = decorridos - len(no_ciclo)
    restantes = dias_ciclo - decorridos
    projecao = medido + media * (sem_medicao + restantes)

    por_data = {d["data"]: d["kwh"] for d in no_ciclo}
    labels, real, proj = [], [], []
    acum = 0.0
    for i in range(dias_ciclo):
        dia = inicio + datetime.timedelta(days=i)
        labels.append(_dm(dia.isoformat()))
        if i < decorridos:
            acum += por_data.get(dia.isoformat(), media)
            real.append(round(acum, 1))
            proj.append(round(acum, 1) if i == decorridos - 1 else None)
        else:
            real.append(None)
            proj.append(round(acum + media * (i - decorridos + 1), 1))

    texto = (f"Ciclo aberto de {_dmy(inicio.isoformat())} a {_dmy(fim.isoformat())} "
             f"({dias_ciclo} dias, fim estimado pela data de leitura anterior). "
             f"{_n(medido)} kWh medidos em {len(no_ciclo)} dias "
             f"({_n(media, 1)} kWh/dia); faltam {restantes} dias. "
             f"Mantido esse ritmo, o ciclo fecha em ~{_n(projecao)} kWh.")
    if fechado["kwh"]:
        var = (projecao - fechado["kwh"]) / fechado["kwh"] * 100
        texto += f" Isso é {_sp(var)} contra {fechado['label']} ({_n(fechado['kwh'])} kWh)."
    notas = []
    if sem_medicao:
        notas.append(f"{sem_medicao} dia(s) do ciclo ainda não vieram no feed diário; "
                     f"foram preenchidos com a média para não subestimar a projeção.")
    precos = [m["preco"] for m in monthly if m["preco"]][-3:]
    faixa = None
    if precos:
        lo, hi = min(precos), max(precos)
        faixa = [round(projecao * lo, 2), round(projecao * hi, 2)]
        notas.append(f"Estimativa grosseira de fatura: {_r(faixa[0])} a {_r(faixa[1])}, "
                     f"aplicando o custo efetivo dos últimos {len(precos)} ciclos "
                     f"({_n(lo, 3)}–{_n(hi, 3)} R$/kWh). Não considera mudança de "
                     f"bandeira, reajuste ou alteração de encargos.")
    cards = [
        {"label": "Medido no ciclo", "value": f"{_n(medido)} kWh",
         "note": f"{len(no_ciclo)} de {decorridos} dias decorridos"},
        {"label": "Média diária", "value": f"{_n(media, 1)} kWh/dia"},
        {"label": "Projeção do ciclo", "value": f"{_n(projecao)} kWh",
         "note": f"{restantes} dias restantes"},
    ]
    if faixa:
        cards.append({"label": "Fatura estimada",
                      "value": f"{_r(faixa[0])} – {_n(faixa[1])}", "note": "faixa grosseira"})
    return {
        "titulo": "Ciclo atual", "texto": texto, "notas": notas, "cards": cards,
        "labels": labels, "real": real, "proj": proj,
        "inicio": inicio.isoformat(), "fim": fim.isoformat(), "dias": dias_ciclo,
        "medido": round(medido, 1), "media": round(media, 2), "restantes": restantes,
        "semMedicao": sem_medicao, "projecao": round(projecao, 1),
        "base": fechado["kwh"], "baseLabel": fechado["label"],
        "destaque": (f"Projeção do ciclo atual: ~{_n(projecao)} kWh "
                     f"({_n(media, 1)} kWh/dia, {restantes} dias restantes)."),
    }


def _meta(ciclo):
    """Turn the reduction goal into a kWh/day allowance for the rest of the cycle."""
    if not ciclo or not ciclo["base"] or not ciclo["restantes"]:
        return None
    alvo = ciclo["base"] * (1 - META_PCT / 100)
    consumido = ciclo["medido"] + ciclo["media"] * ciclo["semMedicao"]
    cota = (alvo - consumido) / ciclo["restantes"]
    cota_empate = (ciclo["base"] - consumido) / ciclo["restantes"]
    alvo_txt = (f"Meta: fechar o ciclo {_n(META_PCT)}% abaixo de {ciclo['baseLabel']}, "
                f"ou seja, até {_n(alvo)} kWh.")
    if cota > 0:
        texto = (f"{alvo_txt} Com {_n(consumido)} kWh já consumidos, restam "
                 f"{_n(alvo - consumido)} kWh para {ciclo['restantes']} dias: "
                 f"no máximo {_n(cota, 1)} kWh/dia, contra os {_n(ciclo['media'], 1)} "
                 f"kWh/dia do ciclo até aqui.")
    else:
        texto = (f"{alvo_txt} Já foram {_n(consumido)} kWh, então a meta não é mais "
                 f"alcançável neste ciclo. ")
        texto += (f"Para pelo menos não passar de {ciclo['baseLabel']} "
                  f"({_n(ciclo['base'])} kWh), o teto é {_n(max(cota_empate, 0), 1)} kWh/dia "
                  f"nos {ciclo['restantes']} dias restantes.")
    return {"titulo": "Meta e cota diária", "texto": texto,
            "cota": round(cota, 2), "alvo": round(alvo, 1),
            "destaque": (f"Cota para bater a meta: {_n(cota, 1)} kWh/dia nos "
                         f"{ciclo['restantes']} dias restantes." if cota > 0 else
                         f"A meta de -{_n(META_PCT)}% já saiu do alcance neste ciclo.")}


def _tendencia(daily):
    """Last 7 measured days against the 7 before them, only if contiguous."""
    if len(daily) < 14:
        return None
    janela = daily[-14:]
    if (_date(janela[-1]["data"]) - _date(janela[0]["data"])).days != 13:
        return None
    ant = sum(d["kwh"] for d in janela[:7]) / 7
    ult = sum(d["kwh"] for d in janela[7:]) / 7
    if not ant:
        return None
    var = (ult - ant) / ant * 100
    return {
        "titulo": "Tendência recente",
        "texto": (f"Os últimos 7 dias medidos ({_dm(janela[7]['data'])} a "
                  f"{_dm(janela[-1]['data'])}) somam {_n(ult, 1)} kWh/dia, contra "
                  f"{_n(ant, 1)} kWh/dia nos 7 anteriores ({_sp(var)})."),
        "destaque": f"Os últimos 7 dias estão {_sp(var)} sobre os 7 anteriores "
                    f"({_n(ant, 1)} → {_n(ult, 1)} kWh/dia).",
    }


def _dias_atipicos(daily):
    """Days above the upper IQR fence of the recent baseline."""
    if len(daily) < 10:
        return None, None
    vals = [d["kwh"] for d in daily]
    q1, med, q3 = _quartis(vals)
    limite = q3 + 1.5 * (q3 - q1)
    fora = [d for d in daily if d["kwh"] > limite]
    stats = {"mediana": round(med, 1), "limite": round(limite, 1)}
    if fora:
        itens = ", ".join(f"{_dm(d['data'])} ({_n(d['kwh'])} kWh, "
                          f"{_n(d['kwh'] - med)} acima da mediana)" for d in fora[-5:])
        texto = (f"Dia(s) acima da linha de base recente (mediana {_n(med, 1)} kWh, "
                 f"limite {_n(limite, 1)} kWh): {itens}. O dado mostra o excesso, "
                 f"não a causa — vale conferir o que rodou nesses dias.")
    else:
        texto = (f"Nenhum dia fora do padrão: a mediana é {_n(med, 1)} kWh/dia e "
                 f"nenhum dia passou de {_n(limite, 1)} kWh.")
    return {"titulo": "Dias atípicos", "texto": texto,
            "destaque": (f"{len(fora)} dia(s) atípico(s) no período medido."
                         if fora else None)}, stats


def _perfil_semana(daily):
    fds = [d["kwh"] for d in daily if _date(d["data"]).weekday() >= 5]
    uteis = [d["kwh"] for d in daily if _date(d["data"]).weekday() < 5]
    if len(fds) < 4 or len(uteis) < 8:
        return None
    mf, mu = sum(fds) / len(fds), sum(uteis) / len(uteis)
    return {
        "titulo": "Padrão semanal",
        "texto": (f"Fins de semana somam {_n(mf, 1)} kWh/dia ({len(fds)} dias) contra "
                  f"{_n(mu, 1)} kWh/dia nos dias úteis ({len(uteis)} dias), "
                  f"{_sp((mf - mu) / mu * 100)}. Com tão poucos dias, trate como "
                  f"indício e não como conclusão."),
    }


def _custo_tendencia(monthly):
    precos = [m for m in monthly if m["preco"]]
    if len(precos) < 13:
        return None
    ult, ant = precos[-1], precos[-13]
    var = (ult["preco"] - ant["preco"]) / ant["preco"] * 100
    return {
        "titulo": "Custo efetivo ao longo do tempo",
        "texto": (f"O custo efetivo saiu de {_n(ant['preco'], 3)} R$/kWh em "
                  f"{ant['label']} para {_n(ult['preco'], 3)} R$/kWh em {ult['label']} "
                  f"({_sp(var)} em 12 meses). Parte da variação da conta vem daí, "
                  f"e não do consumo."),
    }


def _cobertura(daily, hsum, disc):
    hoje = datetime.date.today()
    itens = []
    if daily:
        ultimo = _date(daily[-1]["data"])
        atraso = (hoje - ultimo).days
        buracos = (ultimo - _date(daily[0]["data"])).days + 1 - len(daily)
        itens.append(f"Diário: {len(daily)} dias armazenados, último {_dmy(daily[-1]['data'])} "
                     f"({atraso} dia(s) de atraso)"
                     + (f", {buracos} dia(s) sem leitura no intervalo." if buracos else "."))
    else:
        itens.append("Diário: sem dados. Rode o sync.")
    if hsum:
        ult_h = max(hsum)
        itens.append(f"Horário: {len(hsum)} dias armazenados, último {_dmy(ult_h)} "
                     f"({(hoje - _date(ult_h)).days} dia(s) de atraso).")
    else:
        itens.append("Horário: sem dados — nem todo medidor publica essa série.")
    if disc:
        raz = [d["hourly"] / d["daily"] for d in disc if d["daily"]]
        if raz:
            itens.append(
                f"Em {len(disc)} dias com as duas séries, o somatório horário dá apenas "
                f"~{_n(sum(raz) / len(raz) * 100)}% do total diário faturado. O feed "
                f"horário serve para ver o formato do consumo, não para medir kWh, "
                f"estimar consumo de base ou atribuir gasto a aparelhos.")
    return itens


# --- report -----------------------------------------------------------------

REPORT_HTML = r"""<!doctype html>
<html lang="pt-br"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Copel - consumo de energia</title>
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500;700&display=swap">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4"></script>
<style>
  :root {
    color-scheme: light;
    --bg: #fbfbfc;
    --surface: #ffffff;
    --border: #e6e8ec;
    --ink: #0f172a;      /* 17.4:1 on white */
    --ink-2: #475569;    /* 8.6:1 */
    --ink-3: #64748b;    /* 5.6:1, smallest text */
    --accent: #0e7490;   /* 5.0:1 */
    --ocean: linear-gradient(135deg, #1e3a8a 0%, #0d9488 100%);
    --radius: 16px;
    --shadow-1: 0 1px 2px rgba(15,23,42,.05), 0 2px 6px rgba(15,23,42,.04);
    --shadow-2: 0 1px 2px rgba(15,23,42,.05), 0 6px 16px rgba(15,23,42,.06),
                0 16px 40px rgba(15,23,42,.05);
    --mono: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace;
  }
  * { box-sizing: border-box; }
  body { font: 400 14px/1.75 var(--mono); margin: 0; background: var(--bg); color: var(--ink); }

  .wrap { max-width: 720px; margin: 0 auto; padding: 0 24px; }
  header { padding: 96px 0 0; }
  h1 { margin: 0; font-size: 26px; font-weight: 700; letter-spacing: -.02em; }
  #sub { color: var(--ink-3); font-size: 12.5px; margin-top: 10px; }
  #uc-pick { display: inline-flex; align-items: center; gap: 8px; margin-top: 14px;
             color: var(--ink-3); font-size: 12.5px; }
  #uc-pick select { font: inherit; color: var(--ink); background: var(--surface);
                    border: 1px solid var(--border); border-radius: 8px; padding: 5px 10px; }
  [hidden] { display: none !important; }
  header::after { content: ""; display: block; height: 3px; margin-top: 40px; background: var(--ocean); }

  main { padding-bottom: 96px; }
  section { margin: 72px 0; }
  h2 { font-size: 13px; font-weight: 700; letter-spacing: .1em; text-transform: uppercase;
       color: var(--ink-3); margin: 0 0 24px; }
  h3 { font-size: 14px; font-weight: 700; margin: 40px 0 6px; letter-spacing: -.01em; }
  p { margin: 0 0 16px; color: var(--ink-2); }
  .note { color: var(--ink-3); font-size: 12.5px; line-height: 1.7; }

  .cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 20px; }
  .card { background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius);
          padding: 24px; box-shadow: var(--shadow-1); }
  .card .k { color: var(--ink-3); font-size: 11.5px; letter-spacing: .06em; text-transform: uppercase; }
  .card .v { font-size: 22px; font-weight: 700; margin-top: 12px; letter-spacing: -.02em;
             color: var(--accent); }
  .card .n { color: var(--ink-3); font-size: 11.5px; line-height: 1.6; margin-top: 10px; }

  .chart { position: relative; height: 320px; background: var(--surface);
           border: 1px solid var(--border); border-radius: var(--radius); padding: 20px;
           box-shadow: var(--shadow-1); }
  .chart + .chart { margin-top: 20px; }

  #confianca { background: var(--surface); border: 1px solid var(--border);
               border-radius: var(--radius); padding: 24px 28px; box-shadow: var(--shadow-1); }
  #confianca ul { margin: 0; padding-left: 20px; color: var(--ink-2); font-size: 12.5px; }
  #confianca li { margin: 10px 0; }
  #confianca li::marker { color: var(--accent); }

  #destaques { display: grid; gap: 20px; }
  #destaques div { background: var(--surface); border: 1px solid var(--border);
                   border-radius: var(--radius); padding: 24px 28px; box-shadow: var(--shadow-2); }

  /* .wrap is a class, so it outranks a bare `footer` selector: match it. */
  footer.wrap { border-top: 1px solid var(--border); padding: 32px 24px 112px;
                display: flex; flex-wrap: wrap; justify-content: center;
                gap: 12px 32px; color: var(--ink-3); font-size: 12.5px; }
  footer a { color: var(--accent); text-decoration: none; }
  footer a:hover { text-decoration: underline; }

  @media (max-width: 640px) { header { padding-top: 64px; } section { margin: 56px 0; } }

  /* Print: one A4 page with the decision content. The historical and
     exploratory charts are dropped - they are for reading on screen. */
  @media print {
    @page { size: A4 portrait; margin: 9mm; }
    :root { --shadow-1: none; --shadow-2: none; --radius: 6px; }
    * { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
    html, body { background: #fff; }
    body { font-size: 7.6px; line-height: 1.45; }
    .wrap { max-width: none; padding: 0; }
    main { padding: 0; }
    header { padding: 0; }
    h1 { font-size: 13px; }
    #sub { font-size: 7px; margin-top: 3px; }
    #uc-pick { display: none !important; }
    header::after { height: 2px; margin-top: 7px; }
    section { margin: 9px 0; break-inside: avoid; }
    h2 { font-size: 7px; margin-bottom: 5px; letter-spacing: .08em; }
    h3 { font-size: 7.6px; margin: 7px 0 1px; }
    p { margin: 0 0 4px; }
    .note { font-size: 6.8px; line-height: 1.4; }
    .card, .chart, #confianca, #destaques div { box-shadow: none; break-inside: avoid; }
    .cards { grid-template-columns: repeat(5, 1fr); gap: 6px; }
    .card { padding: 7px 8px; }
    .card .k { font-size: 6.2px; }
    .card .v { font-size: 10.5px; margin-top: 4px; }
    .card .n { font-size: 6.2px; margin-top: 3px; line-height: 1.35; }
    #confianca { padding: 7px 10px; }
    #confianca ul { font-size: 6.8px; padding-left: 11px; }
    #confianca li { margin: 2px 0; }
    #destaques { grid-template-columns: repeat(3, 1fr); gap: 7px; }
    #destaques div { padding: 8px 10px; font-size: 7.4px; }
    /* canvases are bitmaps sized for the screen; Chart.js cannot repaint
       them in time for the print snapshot, so scale them down uniformly
       instead - driving width from a fixed height keeps their own ratio. */
    .chart { height: auto; padding: 6px; }
    .chart canvas { height: 190px !important; width: auto !important;
                    max-width: 100% !important; display: block; margin: 0 auto; }
    #sec-analise, #sec-pordia, #sec-monthly, #sec-daily, #sec-hora, #sec-disc { display: none; }
    footer.wrap { padding: 7px 0 0; gap: 4px 16px; font-size: 6.4px; }
  }
</style></head><body>
<header class="wrap"><h1>Copel &mdash; consumo de energia</h1><div id="sub"></div>
  <label id="uc-pick" hidden>Unidade consumidora<select id="uc"></select></label></header>
<main class="wrap">
  <section id="sec-confianca"><h2>Confiança dos dados</h2><div id="confianca"></div></section>
  <section id="sec-destaques"><h2>O que importa agora</h2><div id="destaques"></div></section>
  <section id="sec-cards" class="cards"></section>

  <section id="sec-conta"><h2 id="conta-titulo"></h2>
    <p id="conta-texto"></p><div id="conta-notas"></div>
    <div class="chart"><canvas id="conta"></canvas></div></section>

  <section id="sec-ciclo"><h2 id="ciclo-titulo"></h2>
    <p id="ciclo-texto"></p>
    <div class="cards" id="ciclo-cards" style="margin-bottom:12px"></div>
    <div id="ciclo-notas"></div>
    <div class="chart"><canvas id="ciclo"></canvas></div></section>

  <section id="sec-meta"><h2 id="meta-titulo"></h2><p id="meta-texto"></p></section>

  <section id="sec-analise"><h2>Análise</h2><div id="analise"></div></section>

  <section id="sec-pordia"><h2>Consumo normalizado e custo efetivo</h2>
    <p class="note">kWh por dia de ciclo (remove o efeito de ciclos mais longos ou mais curtos)
      e o valor da fatura dividido pelo consumo.</p>
    <div class="chart"><canvas id="pordia"></canvas></div></section>

  <section id="sec-monthly"><h2>Consumo mensal e valor da fatura</h2>
    <div class="chart"><canvas id="monthly"></canvas></div></section>

  <section id="sec-daily"><h2>Consumo diário</h2>
    <div class="chart"><canvas id="daily"></canvas></div></section>

  <section id="sec-hora"><h2>Consumo por hora (exploratório)</h2>
    <p class="note">Série horária não fecha com o total faturado: use para ver o formato do
      consumo ao longo do dia, não para contabilizar kWh.</p>
    <div class="chart"><canvas id="hprofile"></canvas></div>
    <div class="chart"><canvas id="hseries"></canvas></div></section>

  <section id="sec-disc"><h2>Diário vs horário (divergência)</h2>
    <p class="note">Total diário faturado contra a soma do feed horário no mesmo dia.</p>
    <div class="chart"><canvas id="disc"></canvas></div></section>
</main>
<footer class="wrap">
  <a href="https://github.com/caarlos0/copel">github.com/caarlos0/copel</a>
  <a href="https://caarlos0.dev">caarlos0.dev</a>
</footer>
<script>
const DATA = __PAYLOAD__;
const $ = id => document.getElementById(id);
const show = (id, on) => { const e = $(id); if (e) e.hidden = !on; };
const el = (t, c, txt) => { const e = document.createElement(t); if (c) e.className = c; if (txt != null) e.textContent = txt; return e; };
const fmt = (v, d = 0) => v == null ? "-" : v.toLocaleString("pt-BR", { minimumFractionDigits: d, maximumFractionDigits: d });
const notas = (host, arr) => (arr || []).forEach(t => $(host).appendChild(el("p", "note", t)));

const C = { ink: "#0f172a", ink2: "#475569", muted: "#94a3b8", faint: "#cbd5e1",
  grid: "#eef0f4", accent: "#0e7490" };
/* cool ocean gradient, deep blue into teal - the one accent, used for data only */
const ocean = c => {
  const a = c.chart.chartArea;
  if (!a) return C.accent;
  const g = c.chart.ctx.createLinearGradient(a.left, a.top, a.right, a.bottom);
  g.addColorStop(0, "#1e3a8a");
  g.addColorStop(1, "#0d9488");
  return g;
};
Chart.defaults.color = C.ink2;
Chart.defaults.font.family = '"JetBrains Mono", monospace';
Chart.defaults.font.size = 11;
Chart.defaults.borderColor = C.grid;
Chart.defaults.plugins.legend.labels.boxWidth = 10;
Chart.defaults.plugins.legend.labels.boxHeight = 10;
Chart.defaults.set("scale", { grid: { color: C.grid, tickColor: "transparent" },
                              border: { color: C.grid } });
Chart.defaults.set("scales.category", { grid: { display: false } });

const base = { responsive: true, maintainAspectRatio: false,
  plugins: { tooltip: {
    backgroundColor: C.ink, padding: 12, cornerRadius: 8, displayColors: false,
    titleFont: { family: '"JetBrains Mono", monospace', weight: "700" },
    bodyFont: { family: '"JetBrains Mono", monospace' },
    callbacks: { label: c => c.dataset.label + ": " + fmt(c.parsed.y, 2) } } } };
let charts = [];
const chart = (id, cfg) => charts.push(new Chart($(id), cfg));

function render(U) {
  charts.forEach(ch => ch.destroy());
  charts = [];
  ["confianca", "destaques", "sec-cards", "conta-notas", "ciclo-cards", "ciclo-notas", "analise"]
    .forEach(id => $(id).replaceChildren());

  $("sub").textContent = "UC " + U.uc + " \u00b7 gerado em " + DATA.generated;

  const ul = el("ul");
  U.coverage.forEach(t => ul.appendChild(el("li", null, t)));
  $("confianca").appendChild(ul);

  show("sec-destaques", U.highlights.length > 0);
  U.highlights.forEach(t => $("destaques").appendChild(el("div", null, t)));

  U.summary.forEach(c => {
    const d = el("div", "card");
    d.appendChild(el("div", "k", c.label));
    d.appendChild(el("div", "v", c.value));
    if (c.note) d.appendChild(el("div", "n", c.note));
    $("sec-cards").appendChild(d);
  });

  show("sec-conta", !!U.billChange);
  if (U.billChange) {
    $("conta-titulo").textContent = U.billChange.titulo;
    $("conta-texto").textContent = U.billChange.texto;
    notas("conta-notas", U.billChange.notas);
    chart("conta", { type: "bar", data: { labels: U.billChange.labels, datasets: [{
      label: "R$", data: U.billChange.valores,
      backgroundColor: c => c.dataIndex === 2 ? C.ink : (c.dataIndex === 1 ? C.muted : ocean(c)) }] },
      options: { ...base, plugins: { ...base.plugins, legend: { display: false } } } });
  }

  show("sec-ciclo", !!U.cycle);
  if (U.cycle) {
    $("ciclo-titulo").textContent = U.cycle.titulo;
    $("ciclo-texto").textContent = U.cycle.texto;
    U.cycle.cards.forEach(c => {
      const d = el("div", "card");
      d.appendChild(el("div", "k", c.label));
      d.appendChild(el("div", "v", c.value));
      if (c.note) d.appendChild(el("div", "n", c.note));
      $("ciclo-cards").appendChild(d);
    });
    notas("ciclo-notas", U.cycle.notas);
    const ds = [
      { label: "Realizado (acumulado)", data: U.cycle.real, borderColor: C.accent, borderWidth: 2.5, pointRadius: 0, tension: .25 },
      { label: "Projeção", data: U.cycle.proj, borderColor: C.accent, borderWidth: 2, borderDash: [5, 4], pointRadius: 0, tension: .25 },
    ];
    if (U.goal) ds.push({ label: "Meta", data: U.cycle.labels.map((_, i) => +(U.goal.alvo * (i + 1) / U.cycle.dias).toFixed(1)),
      borderColor: C.faint, borderWidth: 2, borderDash: [2, 4], pointRadius: 0 });
    chart("ciclo", { type: "line", data: { labels: U.cycle.labels, datasets: ds },
      options: { ...base, spanGaps: false, scales: { y: { title: { display: true, text: "kWh acumulados" } } } } });
  }

  show("sec-meta", !!U.goal);
  if (U.goal) { $("meta-titulo").textContent = U.goal.titulo; $("meta-texto").textContent = U.goal.texto; }

  show("sec-analise", U.insights.length > 0);
  U.insights.forEach(i => {
    $("analise").appendChild(el("h3", null, i.titulo));
    $("analise").appendChild(el("p", null, i.texto));
  });

  show("sec-pordia", U.monthly.some(m => m.kwhDia != null));
  if (U.monthly.some(m => m.kwhDia != null)) {
    chart("pordia", { data: { labels: U.monthly.map(m => m.curto), datasets: [
      { type: "bar", label: "kWh/dia", data: U.monthly.map(m => m.kwhDia), backgroundColor: ocean, yAxisID: "y" },
      { type: "line", label: "R$/kWh", data: U.monthly.map(m => m.preco), borderColor: C.muted, borderWidth: 2, pointRadius: 0, yAxisID: "y1", tension: .25 } ] },
      options: { ...base, scales: { y: { position: "left", title: { display: true, text: "kWh/dia" } },
      y1: { position: "right", grid: { drawOnChartArea: false }, title: { display: true, text: "R$/kWh" } } } } });
  }

  show("sec-monthly", U.monthly.length > 0);
  if (U.monthly.length) {
    chart("monthly", { data: { labels: U.monthly.map(m => m.curto), datasets: [
      { type: "bar", label: "kWh", data: U.monthly.map(m => m.kwh), backgroundColor: ocean, yAxisID: "y" },
      { type: "line", label: "R$", data: U.monthly.map(m => m.cost), borderColor: C.muted, borderWidth: 2, pointRadius: 0, yAxisID: "y1", tension: .25 } ] },
      options: { ...base, scales: { y: { position: "left", title: { display: true, text: "kWh" } },
      y1: { position: "right", grid: { drawOnChartArea: false }, title: { display: true, text: "R$" } } } } });
  }

  show("sec-daily", U.daily.length > 0);
  if (U.daily.length) {
    const dstats = U.dailyStats;
    const dds = [{ type: "bar", label: "kWh/dia", data: U.daily.map(d => d.kwh),
      backgroundColor: c => { const d = U.daily[c.dataIndex];
        return dstats && d && d.kwh > dstats.limite ? C.ink : ocean(c); } }];
    if (dstats) dds.push(
      { type: "line", label: "mediana", data: U.daily.map(() => dstats.mediana), borderColor: C.muted, borderWidth: 2, borderDash: [4, 4], pointRadius: 0 },
      { type: "line", label: "limite de dia atípico", data: U.daily.map(() => dstats.limite), borderColor: C.faint, borderWidth: 2, borderDash: [2, 4], pointRadius: 0 });
    chart("daily", { data: { labels: U.daily.map(d => d.label), datasets: dds }, options: base });
  }

  show("sec-hora", U.hourlyProfile.some(v => v > 0));
  if (U.hourlyProfile.some(v => v > 0)) {
    chart("hprofile", { type: "bar", data: { labels: [...Array(24).keys()].map(h => h + "h"),
      datasets: [{ label: "média kWh por hora do dia", data: U.hourlyProfile, backgroundColor: ocean }] }, options: base });
    chart("hseries", { type: "line", data: { labels: U.hourlySeries.map(p => p.t),
      datasets: [{ label: "kWh", data: U.hourlySeries.map(p => p.kwh), borderColor: C.accent, pointRadius: 0, borderWidth: 1.25 }] },
      options: { ...base, scales: { x: { ticks: { maxTicksLimit: 10 } } } } });
  }

  show("sec-disc", U.discrepancy.length > 0);
  if (U.discrepancy.length) {
    chart("disc", { type: "bar", data: { labels: U.discrepancy.map(d => d.label), datasets: [
      { label: "diário (faturado)", data: U.discrepancy.map(d => d.daily), backgroundColor: ocean },
      { label: "soma do horário", data: U.discrepancy.map(d => d.hourly), backgroundColor: C.faint } ] }, options: base });
  }
}

const pick = $("uc");
DATA.ucs.forEach(u => pick.appendChild(new Option(u.uc, u.uc)));
$("uc-pick").hidden = DATA.ucs.length < 2;
const byUc = uc => DATA.ucs.find(u => u.uc === uc);
const fromHash = () => byUc(new URLSearchParams(location.hash.slice(1)).get("uc"));
const select = U => { pick.value = U.uc; render(U); };
pick.addEventListener("change", () => { location.hash = "uc=" + pick.value; });
window.addEventListener("hashchange", () => select(fromHash() || DATA.ucs[0]));
select(fromHash() || DATA.ucs[0]);
</script></body></html>"""


def cmd_report(c):
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(ROOT, "copel-report.html")
    con = db_connect()
def _report_uc(con, uc):
    """Charts, insights and summary cards for one UC."""
    monthly = []
    for lbl, ano, mes, kwh, val, ini, fim in con.execute(
            "SELECT mes_referencia, ano, mes, consumo_kwh, valor_fatura, data_inicio, data_fim "
            "FROM consumo WHERE uc = ? ORDER BY ano, mes", (uc,)):
        ini, fim = (_iso(ini) if ini else None), (_iso(fim) if fim else None)
        dias = (_date(fim) - _date(ini)).days + 1 if ini and fim else None
        cost = _brl(val)
        monthly.append({
            "label": lbl, "curto": f"{MESES[mes - 1]}/{str(ano)[2:]}", "ano": ano, "mes": mes,
            "kwh": kwh, "cost": cost or None, "inicio": ini, "fim": fim, "dias": dias,
            "kwhDia": round(kwh / dias, 2) if kwh and dias else None,
            "preco": round(cost / kwh, 4) if cost and kwh else None,
        })
    daily = [{"data": r[0], "label": _dm(r[0]), "kwh": r[1]} for r in
             con.execute("SELECT data, consumo_kwh FROM consumo_dia "
                         "WHERE uc = ? AND consumo_kwh IS NOT NULL ORDER BY data", (uc,))]
    hourly_rows = con.execute("SELECT data, hora, consumo_kwh FROM consumo_hora "
                              "WHERE uc = ? ORDER BY data, hora", (uc,)).fetchall()
    hsum = {r[0]: round(r[1], 2) for r in
            con.execute("SELECT data, SUM(consumo_kwh) FROM consumo_hora "
                        "WHERE uc = ? GROUP BY data", (uc,))}

    prof, cnt = [0.0] * 24, [0] * 24
    for _, hora, k in hourly_rows:
        h = int(hora[:2])
        prof[h] += k or 0
        cnt[h] += 1
    hourly_profile = [round(prof[i] / cnt[i], 3) if cnt[i] else 0 for i in range(24)]
    hourly_series = [{"t": f"{_dm(d)} {hora[:5]}", "kwh": k} for d, hora, k in hourly_rows]
    disc = [{"data": d["data"], "label": d["label"], "daily": d["kwh"], "hourly": hsum[d["data"]]}
            for d in daily if d["data"] in hsum]

    conta = _variacao_conta(monthly)
    ciclo = _ciclo_atual(monthly, daily)
    meta = _meta(ciclo)
    tend = _tendencia(daily)
    atipicos, dstats = _dias_atipicos(daily)
    insights = [x for x in (tend, atipicos, _ano_anterior(monthly),
                            _perfil_semana(daily), _custo_tendencia(monthly)) if x]

    highlights = [x["destaque"] for x in (ciclo, conta, tend, meta, atipicos)
                  if x and x.get("destaque")][:3]

    summary = []
    if monthly:
        summary.append({"label": "Período", "value": f"{monthly[0]['label']} – {monthly[-1]['label']}",
                        "note": f"{len(monthly)} ciclos"})
        last = monthly[-1]
        summary.append({"label": f"Último ciclo ({last['label']})",
                        "value": f"{_n(last['kwh'])} kWh",
                        "note": (_r(last["cost"]) + f" · {_n(last['kwhDia'], 1)} kWh/dia")
                        if last["cost"] and last["kwhDia"] else None})
        comdia = [m["kwhDia"] for m in monthly[-12:] if m["kwhDia"]]
        if comdia:
            summary.append({"label": "Média 12 ciclos",
                            "value": f"{_n(sum(comdia) / len(comdia), 1)} kWh/dia"})
        if last["preco"]:
            summary.append({"label": "Custo efetivo", "value": f"{_n(last['preco'], 3)} R$/kWh",
                            "note": "fatura ÷ kWh, com impostos e encargos"})
    if ciclo:
        summary.append({"label": "Ciclo atual", "value": f"{_n(ciclo['projecao'])} kWh",
                        "note": "projeção"})

    return {
        "uc": uc,
        "monthly": monthly, "daily": daily, "dailyStats": dstats,
        "hourlyProfile": hourly_profile, "hourlySeries": hourly_series, "discrepancy": disc,
        "billChange": conta, "cycle": ciclo, "goal": meta,
        "insights": [{"titulo": i["titulo"], "texto": i["texto"]} for i in insights],
        "highlights": highlights, "summary": summary,
        "coverage": _cobertura(daily, hsum, disc),
        "hourlyDays": len(hsum),
    }


def cmd_report(c):
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(ROOT, "copel-report.html")
    con = db_connect()
    ucs = [_report_uc(con, uc) for uc in _stored_ucs(c, con)]
    con.close()
    ucs = [u for u in ucs if u["monthly"] or u["daily"] or u["hourlySeries"]]
    if not ucs:
        print("sem dados ainda - rode 'sync' primeiro")
        return
    payload = {
        "generated": datetime.datetime.now().strftime("%d/%m/%Y %H:%M"),
        "ucs": ucs,
    }
    html = REPORT_HTML.replace("__PAYLOAD__", json.dumps(payload, ensure_ascii=False))
    with open(out, "w") as f:
        f.write(html)
    print(f"gerado {out}")
    for u in ucs:
        print(f"  UC {u['uc']}: {len(u['monthly'])} ciclos, {len(u['daily'])} dias, "
              f"{u['hourlyDays']} dias com dados horários")


if __name__ == "__main__":
    cmds = {"sync": cmd_sync, "dia": cmd_dia, "hora": cmd_hora, "report": cmd_report,
            "consumo": cmd_consumo, "json": cmd_json, "csv": cmd_csv,
            "faturas": cmd_faturas}
    cmd = sys.argv[1] if len(sys.argv) > 1 else "sync"
    if cmd not in cmds:
        raise SystemExit(f"comando desconhecido: {cmd}\n\n{__doc__.split('Usage:')[1].strip(chr(10))}")
    cmds[cmd](Copel())
