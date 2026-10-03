"""Builds the report payload and renders it into the HTML template."""

import datetime
import json
import os

from .analysis import (ano_anterior, ciclo_atual, cobertura, custo_tendencia,
                       dias_atipicos, meta, perfil_semana, tendencia,
                       variacao_conta)
from .db import cobertura_ciclos
from .fmt import MESES, dd_mm, dd_mm_yyyy, iso_date, money, num, parse_brl, to_date

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "report.html")
PDF_SHARED = os.path.join(os.path.dirname(TEMPLATE), "pdf.js")
PDF_SCRIPT = os.path.join(os.path.dirname(TEMPLATE), "report_pdf.js")


def render(payload):
    """Embed the payload in the template."""
    with open(TEMPLATE) as template, open(PDF_SHARED) as shared, open(PDF_SCRIPT) as script:
        return (template.read()
                .replace("__PDF_SCRIPT__", shared.read() + "\n" + script.read())
                .replace("__PAYLOAD__", json.dumps(payload, ensure_ascii=False)))


def hourly_days(rows):
    """Group stored hourly rows by day and hide a trailing unreported zero run."""
    by_day = {}
    for data, hora, kwh in rows:
        by_day.setdefault(data, []).append((hora, kwh))

    days = []
    for data, day_rows in by_day.items():
        values = {int(hora[:2]): kwh for hora, kwh in day_rows}
        last = max((hour for hour, kwh in values.items() if kwh), default=-1)
        incomplete = last < 23 or any(values.get(hour) is None for hour in range(24))
        days.append({
            "data": data,
            "points": [
                {"hora": f"{hour:02d}:00", "kwh": values.get(hour) if hour <= last else None}
                for hour in range(24)
            ],
            "incomplete": incomplete,
        })
    return days


def daily_series(stored, start, end):
    """Keep calendar days in the display, including unreported readings."""
    first, last = to_date(start), to_date(end)
    result = []
    for offset in range((last - first).days + 1):
        date = (first + datetime.timedelta(days=offset)).isoformat()
        result.append({"data": date, "label": dd_mm(date), "kwh": stored.get(date)})
    return result


def report_uc(con, uc, as_of=None):
    """Charts, insights and summary cards for one UC."""
    as_of = as_of or datetime.date.today()
    monthly = []
    for lbl, ano, mes, kwh, val, ini, fim in con.execute(
            "SELECT mes_referencia, ano, mes, consumo_kwh, valor_fatura, data_inicio, data_fim "
            "FROM consumo WHERE uc = ? ORDER BY ano, mes", (uc,)):
        ini, fim = (iso_date(ini) if ini else None), (iso_date(fim) if fim else None)
        dias = (to_date(fim) - to_date(ini)).days + 1 if ini and fim else None
        cost = parse_brl(val)
        monthly.append({
            "label": lbl, "curto": f"{MESES[mes - 1]}/{str(ano)[2:]}", "ano": ano, "mes": mes,
            "kwh": kwh, "cost": cost, "inicio": ini, "fim": fim, "dias": dias,
            "kwhDia": round(kwh / dias, 2) if kwh is not None and dias else None,
            "preco": round(cost / kwh, 4) if cost is not None and kwh else None,
        })
    daily = [{"data": r[0], "label": dd_mm(r[0]), "kwh": r[1]} for r in
             con.execute("SELECT data, consumo_kwh FROM consumo_dia "
                         "WHERE uc = ? AND consumo_kwh IS NOT NULL ORDER BY data", (uc,))]
    hourly_rows = con.execute("SELECT data, hora, consumo_kwh FROM consumo_hora "
                              "WHERE uc = ? ORDER BY data, hora", (uc,)).fetchall()
    hsum = {r[0]: round(r[1], 2) for r in
            con.execute("SELECT data, SUM(consumo_kwh) FROM consumo_hora "
                        "WHERE uc = ? AND consumo_kwh IS NOT NULL GROUP BY data", (uc,))}

    # The feed sometimes stops mid-day and pads the rest with 0.00, and asking
    # again later returns the same cut-off day. A house on grid supply always
    # imports something at night, so a zero run reaching 23h is taken as not
    # reported rather than as zero load. Midday zeros stay: they are real when
    # solar covers the load.
    hourly_series, incompletos = [], set()
    hourly = hourly_days(hourly_rows)
    prof, cnt = [0.0] * 24, [0] * 24
    for day in hourly:
        if day["incomplete"]:
            incompletos.add(day["data"])
        for point in day["points"]:
            hora, k = point["hora"], point["kwh"]
            if k is not None:
                prof[int(hora[:2])] += k
                cnt[int(hora[:2])] += 1
    if hourly:
        values = {(day["data"], p["hora"]): p["kwh"] for day in hourly for p in day["points"]}
        for day in daily_series({}, hourly[0]["data"], hourly[-1]["data"]):
            for hour in range(24):
                time = f"{hour:02d}:00"
                hourly_series.append({
                    "t": f"{dd_mm_yyyy(day['data'])} {time}",
                    "kwh": values.get((day["data"], time)),
                })
    hourly_profile = [round(prof[i] / cnt[i], 3) if cnt[i] else None for i in range(24)]
    disc = [{"data": d["data"], "label": d["label"], "daily": d["kwh"], "hourly": hsum[d["data"]]}
            for d in daily if d["data"] in hsum and d["data"] not in incompletos]

    conta = variacao_conta(monthly)
    ciclo = ciclo_atual(monthly, daily, as_of)
    goal = meta(ciclo)
    tend = tendencia(daily)
    atipicos, dstats = dias_atipicos(daily)
    insights = [x for x in (tend, atipicos, ano_anterior(monthly),
                            perfil_semana(daily), custo_tendencia(monthly)) if x]

    highlights = [x["destaque"] for x in (goal, conta, tend, ciclo, atipicos)
                  if x and x.get("destaque")][:3]

    summary = []
    if ciclo:
        note = "projeção"
        if ciclo["faixa"]:
            note = (f"fatura estimada: {money(ciclo['faixa'][0], 0)}"
                    f"–{num(ciclo['faixa'][1])}")
        summary.append({"label": "Ciclo atual", "value": f"≈{num(ciclo['projecao'])} kWh",
                        "note": note})
    if goal:
        summary.append({
            "label": "Cota a partir de amanhã",
            "value": f"{num(goal['cota'], 1)} kWh/dia" if goal["cota"] >= 0 else "Meta ultrapassada",
            "note": ("estimativa · " if ciclo["semMedicao"] else "")
                    + f"meta: {num(goal['alvo'])} kWh · {ciclo['restantes']} dias restantes",
        })
    if monthly:
        last = monthly[-1]
        note = []
        if last["cost"] is not None:
            note.append(money(last["cost"]))
        if last["kwhDia"] is not None:
            note.append(f"{num(last['kwhDia'], 1)} kWh/dia")
        summary.append({"label": f"Último ciclo ({last['label']})",
                        "value": f"{num(last['kwh'])} kWh" if last["kwh"] is not None else "Não informado",
                        "note": " · ".join(note)})
        comdia = [m["kwhDia"] for m in monthly[-12:] if m["kwhDia"] is not None]
        if comdia:
            summary.append({"label": f"Média {len(comdia)} ciclos",
                            "value": f"{num(sum(comdia) / len(comdia), 1)} kWh/dia"})
        if last["preco"] is not None:
            summary.append({"label": "Custo efetivo", "value": f"{num(last['preco'], 3)} R$/kWh",
                            "note": "fatura ÷ kWh, com impostos e encargos"})

    ciclos_cob = cobertura_ciclos(con, uc)
    curto = {m["label"]: m["curto"] for m in monthly}
    freshness = []
    lag = 0
    for label, dates in (("Diário", [d["data"] for d in daily]), ("Horário", list(hsum))):
        if dates:
            last = max(dates)
            days = (as_of - to_date(last)).days
            lag = max(lag, days)
            freshness.append(f"{label} até {dd_mm_yyyy(last)} ({days} dia(s) de atraso)")
        else:
            freshness.append(f"{label}: sem leituras")
    display_daily = (daily_series({d["data"]: d["kwh"] for d in daily},
                                 daily[0]["data"], daily[-1]["data"]) if daily else [])

    return {
        "uc": uc,
        "period": (f"Faturas: {monthly[0]['label']} – {monthly[-1]['label']} · {len(monthly)} ciclos"
                   if monthly else "Sem faturas armazenadas"),
        "freshness": ". ".join(freshness) + ".", "stale": lag > 0,
        "monthly": monthly, "daily": display_daily, "dailyStats": dstats,
        "hourlyProfile": hourly_profile, "hourlySeries": hourly_series, "discrepancy": disc,
        "billChange": conta, "cycle": ciclo, "goal": goal,
        "insights": [{"titulo": i["titulo"], "texto": i["texto"]} for i in insights],
        "highlights": highlights, "summary": summary,
        "coverage": cobertura(daily, hsum, disc, len(incompletos),
                              [c for c in ciclos_cob if not c["completo"]], as_of),
        "cycleCoverage": [{**c, "curto": curto.get(c["mes"], c["mes"]),
                           "pct": round(c["kwh_armazenado"] / c["kwh_faturado"] * 100, 1)
                           if c["kwh_faturado"] else None} for c in ciclos_cob],
        "hourlyDays": len(hsum),
    }
