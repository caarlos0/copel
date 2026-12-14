"""SQLite schema, the sync routine and stored-data lookups."""

import contextlib
import dataclasses
import datetime
import json
import sqlite3

from .api import daily_readings
from .config import (DAILY_BACKFILL_FLOOR, DAILY_BACKFILL_STOP_AFTER,
                     HOURLY_LOOKBACK_DAYS)
from .fmt import iso_date, mes_ano


def connect(path):
    """Open the database at `path`, creating or migrating the schema."""
    con = sqlite3.connect(path)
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
            source      TEXT NOT NULL DEFAULT 'smart',
            updated_at  TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (uc, data, hora)
        )
    """)
    if "source" not in {r[1] for r in con.execute("PRAGMA table_info(consumo_hora)")}:
        con.execute("ALTER TABLE consumo_hora ADD COLUMN source TEXT NOT NULL DEFAULT 'smart'")
    con.commit()
    return con


def stored_ucs(c, con):
    """UCs to read the stored data of: the configured one, else every UC in the
    db. Stays offline so the db commands work without a login."""
    if c is not None and c._uc:
        return [c._uc]
    return [r[0] for r in con.execute("SELECT uc FROM consumo "
                                      "UNION SELECT uc FROM consumo_dia "
                                      "UNION SELECT uc FROM consumo_hora ORDER BY uc")]


def past_cycles(hoje=None):
    """Billing references (month, year), newest first, from the current month
    back to the oldest one the app offers. Callers are expected to stop early,
    once Copel has refused a few in a row."""
    d = hoje or datetime.date.today()
    mes, ano = d.month, d.year
    while (ano, mes) >= (DAILY_BACKFILL_FLOOR[1], DAILY_BACKFILL_FLOOR[0]):
        yield mes, ano
        mes -= 1
        if mes == 0:
            mes, ano = 12, ano - 1


def cobertura_ciclos(con, uc):
    """How much of each closed billing cycle the stored daily series covers.

    Cycles we never captured a single day of are skipped: they predate the
    database and say nothing useful. Cycles with no billed total are skipped
    too, since there is nothing to reconcile them against. Everything else is
    reported, complete or not, so the report can chart the daily sum against
    what was actually billed."""
    hoje = datetime.date.today()
    out = []
    for mes_ref, kwh, ini, fim in con.execute(
            "SELECT mes_referencia, consumo_kwh, data_inicio, data_fim FROM consumo "
            "WHERE uc = ? AND data_inicio IS NOT NULL AND data_fim IS NOT NULL "
            "AND consumo_kwh IS NOT NULL "
            "ORDER BY ano, mes", (uc,)):
        try:
            ini = datetime.date.fromisoformat(iso_date(ini))
            fim = datetime.date.fromisoformat(iso_date(fim))
        except ValueError:
            continue
        if fim >= hoje:
            continue  # still open, the feed can still fill it in
        dias = (fim - ini).days + 1
        lidos, soma = con.execute(
            "SELECT COUNT(*), COALESCE(SUM(consumo_kwh), 0) FROM consumo_dia "
            "WHERE uc = ? AND consumo_kwh IS NOT NULL AND data BETWEEN ? AND ?",
            (uc, ini.isoformat(), fim.isoformat())).fetchone()
        if not lidos:
            continue  # never captured
        out.append({
            "mes": mes_ref, "inicio": ini.isoformat(), "fim": fim.isoformat(),
            "dias": dias, "lidos": lidos, "faltando": dias - lidos,
            "completo": lidos >= dias,
            "kwh_faturado": kwh, "kwh_armazenado": round(soma, 2),
        })
    return out


def save_hours(con, uc, iso, hours):
    """Replace an hourly snapshot, preserving missing hours and its source."""
    existing = con.execute(
        "SELECT hora, consumo_kwh, source FROM consumo_hora "
        "WHERE uc = ? AND data = ? ORDER BY hora", (uc, iso)).fetchall()
    rows = sorted((r["hora"], r["consumo"], r.get("source", "smart")) for r in hours)
    if rows != existing:
        con.execute("DELETE FROM consumo_hora WHERE uc = ? AND data = ?", (uc, iso))
        con.executemany(
            "INSERT INTO consumo_hora (uc, data, hora, consumo_kwh, source, updated_at) "
            "VALUES (?,?,?,?,?,datetime('now'))",
            [(uc, iso, hora, kwh, source) for hora, kwh, source in rows])
    return not existing


def sync(c, con, as_of=None):
    """Upsert monthly rows for every UC (re-fetching only the latest stored
    year plus newer years), fresh nested readings, and legacy smart history."""
    ucs = c.all_ucs()
    today = as_of or datetime.date.today()
    inserted = updated = day_ins = day_upd = day_feed = hour_days = 0
    for uc in ucs:
        fresh = {}
        row = con.execute("SELECT MAX(ano) FROM consumo WHERE uc = ?", (uc,)).fetchone()
        max_year = row[0]
        anos = c.anos(uc)
        to_fetch = [a for a in anos if max_year is None or int(a) >= max_year]
        for ano in to_fetch:
            for m in c.consumo_ano(uc, ano):
                for iso, total, hours in daily_readings(m, today):
                    fresh[iso] = (total, hours)
                mes, year = mes_ano(m["mesReferencia"])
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

        # daily consumption: the open cycle, plus the past cycles Copel still
        # serves. `atual` alone loses whatever was not captured before a cycle
        # closed, so the mesAnoRef backfill is what keeps the history honest.
        dias = list(c.consumo_diario(uc))
        vazios = 0
        for mes, ano in past_cycles(today):
            ciclo = c.consumo_diario_ref(uc, mes, ano)
            if ciclo:
                dias += ciclo
                vazios = 0
            else:
                vazios += 1
                if vazios >= DAILY_BACKFILL_STOP_AFTER:
                    break
        dias = {iso_date(d["data"]): d["consumo"] for d in dias}
        for iso, (total, hours) in fresh.items():
            if ({h["hora"] for h in hours} == {f"{h:02d}:00:00" for h in range(24)}
                    and all(h["consumo"] is not None for h in hours)):
                dias[iso] = total
        day_feed += len(dias)

        for iso, kwh in dias.items():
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

        for iso, (_, hours) in fresh.items():
            if hours:
                hour_days += save_hours(con, uc, iso, hours)

        # Keep the legacy rolling window for days absent from the fresh feed.
        for i in range(1, HOURLY_LOOKBACK_DAYS + 1):
            dt = today - datetime.timedelta(days=i)
            iso = dt.isoformat()
            if con.execute("SELECT 1 FROM consumo_hora WHERE uc = ? AND data = ? LIMIT 1",
                           (uc, iso)).fetchone():
                continue  # already captured
            hours = c.consumo_hora_smart(uc, dt.day, dt.month, dt.year)
            if not any(r.get("consumo", 0) for r in hours):
                continue  # not available yet (recent lag) or no hourly resolution
            hour_days += save_hours(con, uc, iso, hours)
        con.commit()
    return ucs, (inserted, updated), (day_ins, day_upd, day_feed), hour_days


@dataclasses.dataclass(frozen=True)
class SyncSummary:
    """What one sync wrote. `daily_feed` is how many days the API served in
    total; zero means no daily data came back at all."""

    ucs: list
    monthly_inserted: int
    monthly_updated: int
    daily_inserted: int
    daily_updated: int
    daily_feed: int
    hourly_days: int


def sync_path(client, db_path, as_of=None):
    """Run a full sync into the database at `db_path`, as `copel sync` does."""
    with contextlib.closing(connect(db_path)) as con:
        ucs, (m_ins, m_upd), (d_ins, d_upd, d_feed), h_days = sync(client, con, as_of)
    return SyncSummary(ucs, m_ins, m_upd, d_ins, d_upd, d_feed, h_days)
