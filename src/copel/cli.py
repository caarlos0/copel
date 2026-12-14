"""Command line: argument dispatch and the commands themselves."""

import contextlib
import csv
import datetime
import json
import os
import sys

from . import aneel, bill, config, report
from .api import Copel
from .db import cobertura_ciclos, connect, save_hours, stored_ucs, sync
from .errors import CopelAuthError, CopelError
from .fmt import dd_mm_yyyy, num

USAGE = """Usage:
  copel sync           incremental update of copel.db (default)
  copel report [file]  HTML report with charts (needs a CDN to view)
  copel bill [file]    monthly bill HTML with daily and hourly charts
  copel dia            daily kWh stored in the db (table)
  copel hora [D/M/Y]   hourly kWh for a day (default: yesterday)
  copel consumo        monthly consumption history from the API (table)
  copel json           monthly history as JSON, one entry per UC
  copel faturas        invoices
  copel csv > out.csv  monthly history as CSV, with a leading uc column"""

_ENV = None


def cfg(key):
    """A setting from ./.env, else from the environment. Read on first use."""
    global _ENV
    if _ENV is None:
        _ENV = {}
        path = os.path.join(config.ROOT, ".env")
        if os.path.exists(path):
            for line in open(path):
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    _ENV[k.strip()] = v.strip().strip('"').strip("'")
    return _ENV.get(key) or os.environ.get(key)


def client():
    """The Copel client configured from .env, with its state in the cwd."""
    return Copel(cfg("COPEL_CPF"), cfg("COPEL_PASSWORD"), state_path=config.STATE_PATH,
                 device_id=cfg("DEVICE_ID"), copel_id=cfg("COPEL_ID"), uc=cfg("UC"))


def cmd_sync(c):
    con = connect()
    ucs, (m_ins, m_upd), (d_ins, d_upd, d_feed), h_days = sync(c, con)
    months = con.execute("SELECT COUNT(*) FROM consumo").fetchone()[0]
    days = con.execute("SELECT COUNT(*) FROM consumo_dia").fetchone()[0]
    last_day = con.execute("SELECT MAX(data) FROM consumo_dia").fetchone()[0]
    hours = con.execute("SELECT COUNT(*) FROM consumo_hora").fetchone()[0]
    hour_days = con.execute("SELECT COUNT(DISTINCT data) FROM consumo_hora").fetchone()[0]
    avisos = [(uc, c) for uc in ucs for c in cobertura_ciclos(con, uc) if not c["completo"]]
    con.close()
    print(f"UCs sincronizadas: {', '.join(ucs)}")
    print(f"mensal:  +{m_ins} novos, {m_upd} atualizados ({months} no total)")
    print(f"diário:  +{d_ins} novos, {d_upd} atualizados ({days} no total, último {last_day})")
    print(f"horário: +{h_days} dias novos ({hours} horas em {hour_days} dias)")
    print(f"banco: {config.DB_PATH}")
    if not d_feed:
        print("\naviso: nenhum dia veio do feed diário, nem do ciclo aberto nem do\n"
              "  histórico. Verifique o login e a conectividade.")
    if avisos:
        print("\nleitura diária parcial (a Copel não publica todos os dias do ciclo;\n"
              "os totais mensais, que vêm da fatura, estão completos):")
        for uc, ciclo in avisos:
            perdido = (ciclo["kwh_faturado"] or 0) - ciclo["kwh_armazenado"]
            pct = perdido / ciclo["kwh_faturado"] * 100 if ciclo["kwh_faturado"] else 0
            print(f"  {ciclo['mes']}  {ciclo['lidos']:>2}/{ciclo['dias']} dias  "
                  f"{num(ciclo['kwh_armazenado']):>6} de {num(ciclo['kwh_faturado']):>6} kWh"
                  f"  ({num(pct, 1)}% de fora)")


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
    con = connect()
    per_uc = [(uc, con.execute("SELECT data, consumo_kwh FROM consumo_dia WHERE uc = ? ORDER BY data",
                               (uc,)).fetchall()) for uc in stored_ucs(c, con)]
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
            print(f"{dd_mm_yyyy(data):>12}  {kwh:>5}")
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
        with contextlib.closing(connect()) as con:
            if not any(r.get("source") == "grafico" for r in rows):
                cached = con.execute(
                    "SELECT hora, consumo_kwh FROM consumo_hora "
                    "WHERE uc=? AND data=? AND source='grafico' ORDER BY hora",
                    (uc, iso)).fetchall()
                if cached:
                    rows = [{"hora": hora, "consumo": kwh, "source": "grafico"}
                            for hora, kwh in cached]
            if i:
                print()
            print(f"UC {uc} - horário de {d:02d}/{m:02d}/{y}\n")
            for r in rows:
                print(f"  {r['hora'][:5]}  {r['consumo']:>6}")
            total = sum(r["consumo"] for r in rows)
            print(f"\ntotal {total:.2f} kWh")
            if len(rows) < 24:
                print("(leitura parcial - nem todas as horas foram publicadas)")
            if total > 0 or any(r.get("source") == "grafico" for r in rows):
                save_hours(con, uc, iso, rows)
                con.commit()
                stored = True
            else:
                print("(tudo zerado - não salvo; este medidor não tem resolução horária)")
    if stored:
        print(f"\nsalvo em {config.DB_PATH}")


def cmd_report(c):
    out = sys.argv[2] if len(sys.argv) > 2 else config.REPORT_PATH
    con = connect()
    goal = float(cfg("META_REDUCAO_PCT") or 10)
    ucs = [report.report_uc(con, uc, goal_pct=goal) for uc in stored_ucs(c, con)]
    con.close()
    ucs = [u for u in ucs if u["monthly"] or u["daily"] or u["hourlySeries"]]
    if not ucs:
        print("sem dados ainda - rode 'sync' primeiro")
        return
    payload = {
        "generated": datetime.datetime.now().strftime("%d/%m/%Y %H:%M"),
        "ucs": ucs,
    }
    with open(out, "w") as f:
        f.write(report.render(payload))
    print(f"gerado {out}")
    for u in ucs:
        days = sum(d["kwh"] is not None for d in u["daily"])
        print(f"  UC {u['uc']}: {len(u['monthly'])} ciclos, {days} dias, "
              f"{u['hourlyDays']} dias com dados horários")


def cmd_bill(c):
    out = sys.argv[2] if len(sys.argv) > 2 else config.BILL_PATH
    con = connect()
    stored = stored_ucs(c, con)
    if not any(con.execute("SELECT 1 FROM consumo WHERE uc = ? LIMIT 1", (uc,)).fetchone()
               for uc in stored):
        con.close()
        print("sem faturas ainda - rode 'sync' primeiro")
        return
    flags, warning = aneel.load_flags(config.ANEEL_FLAGS_PATH)
    if warning:
        print(f"aviso: {warning}", file=sys.stderr)
    ucs = [bill.bill_uc(con, uc, flags) for uc in stored]
    con.close()
    ucs = [u for u in ucs if u["bills"]]
    payload = {
        "generated": datetime.datetime.now().strftime("%d/%m/%Y %H:%M"),
        "ucs": ucs,
    }
    with open(out, "w") as f:
        f.write(bill.render(payload))
    print(f"gerado {out}")
    for u in ucs:
        print(f"  UC {u['uc']}: {len(u['bills'])} faturas")


COMMANDS = {"sync": cmd_sync, "dia": cmd_dia, "hora": cmd_hora, "report": cmd_report,
            "bill": cmd_bill,
            "consumo": cmd_consumo, "json": cmd_json, "csv": cmd_csv,
            "faturas": cmd_faturas}


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "sync"
    if cmd not in COMMANDS:
        raise SystemExit(f"comando desconhecido: {cmd}\n\n{USAGE}")
    try:
        COMMANDS[cmd](client())
    except CopelAuthError as e:
        if not (cfg("COPEL_CPF") and cfg("COPEL_PASSWORD")):
            raise SystemExit("Set COPEL_CPF and COPEL_PASSWORD in .env") from None
        raise SystemExit(str(e)) from None
    except CopelError as e:
        raise SystemExit(str(e)) from None
