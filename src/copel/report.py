"""Builds the report payload and renders it into the HTML template."""

import json
import os

from .analysis import (ano_anterior, ciclo_atual, cobertura, custo_tendencia,
                       dias_atipicos, meta, perfil_semana, tendencia,
                       variacao_conta)
from .db import cobertura_ciclos
from .fmt import MESES, dd_mm, iso_date, money, num, parse_brl, to_date

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "report.html")


def render(payload):
    """Embed the payload in the template."""
    with open(TEMPLATE) as f:
        return f.read().replace("__PAYLOAD__", json.dumps(payload, ensure_ascii=False))


def hourly_days(rows):
    """Group stored hourly rows by day and hide a trailing unreported zero run."""
    by_day = {}
    for data, hora, kwh in rows:
        by_day.setdefault(data, []).append((hora, kwh))

    days = []
    for data, day_rows in by_day.items():
        last = max((i for i, (_, kwh) in enumerate(day_rows) if kwh), default=-1)
        incomplete = len(day_rows) < 24 or last < len(day_rows) - 1
        days.append({
            "data": data,
            "points": [
                {"hora": hora[:5], "kwh": kwh if i <= last else None}
                for i, (hora, kwh) in enumerate(day_rows)
            ],
            "incomplete": incomplete,
        })
    return days


def report_uc(con, uc):
    """Charts, insights and summary cards for one UC."""
    monthly = []
    for lbl, ano, mes, kwh, val, ini, fim in con.execute(
            "SELECT mes_referencia, ano, mes, consumo_kwh, valor_fatura, data_inicio, data_fim "
            "FROM consumo WHERE uc = ? ORDER BY ano, mes", (uc,)):
        ini, fim = (iso_date(ini) if ini else None), (iso_date(fim) if fim else None)
        dias = (to_date(fim) - to_date(ini)).days + 1 if ini and fim else None
        cost = parse_brl(val)
        monthly.append({
            "label": lbl, "curto": f"{MESES[mes - 1]}/{str(ano)[2:]}", "ano": ano, "mes": mes,
            "kwh": kwh, "cost": cost or None, "inicio": ini, "fim": fim, "dias": dias,
            "kwhDia": round(kwh / dias, 2) if kwh and dias else None,
            "preco": round(cost / kwh, 4) if cost and kwh else None,
        })
    daily = [{"data": r[0], "label": dd_mm(r[0]), "kwh": r[1]} for r in
             con.execute("SELECT data, consumo_kwh FROM consumo_dia "
                         "WHERE uc = ? AND consumo_kwh IS NOT NULL ORDER BY data", (uc,))]
    hourly_rows = con.execute("SELECT data, hora, consumo_kwh FROM consumo_hora "
                              "WHERE uc = ? ORDER BY data, hora", (uc,)).fetchall()
    hsum = {r[0]: round(r[1], 2) for r in
            con.execute("SELECT data, SUM(consumo_kwh) FROM consumo_hora "
                        "WHERE uc = ? GROUP BY data", (uc,))}

    # The feed sometimes stops mid-day and pads the rest with 0.00, and asking
    # again later returns the same cut-off day. A house on grid supply always
    # imports something at night, so a zero run reaching 23h is taken as not
    # reported rather than as zero load. Midday zeros stay: they are real when
    # solar covers the load.
    hourly_series, incompletos = [], set()
    prof, cnt = [0.0] * 24, [0] * 24
    for day in hourly_days(hourly_rows):
        if day["incomplete"]:
            incompletos.add(day["data"])
        for point in day["points"]:
            hora, k = point["hora"], point["kwh"]
            hourly_series.append({"t": f"{dd_mm(day['data'])} {hora}", "kwh": k})
            if k is not None:
                prof[int(hora[:2])] += k
                cnt[int(hora[:2])] += 1
    hourly_profile = [round(prof[i] / cnt[i], 3) if cnt[i] else 0 for i in range(24)]
    disc = [{"data": d["data"], "label": d["label"], "daily": d["kwh"], "hourly": hsum[d["data"]]}
            for d in daily if d["data"] in hsum and d["data"] not in incompletos]

    conta = variacao_conta(monthly)
    ciclo = ciclo_atual(monthly, daily)
    goal = meta(ciclo)
    tend = tendencia(daily)
    atipicos, dstats = dias_atipicos(daily)
    insights = [x for x in (tend, atipicos, ano_anterior(monthly),
                            perfil_semana(daily), custo_tendencia(monthly)) if x]

    highlights = [x["destaque"] for x in (ciclo, conta, tend, goal, atipicos)
                  if x and x.get("destaque")][:3]

    summary = []
    if monthly:
        summary.append({"label": "Período", "value": f"{monthly[0]['label']} – {monthly[-1]['label']}",
                        "note": f"{len(monthly)} ciclos"})
        last = monthly[-1]
        summary.append({"label": f"Último ciclo ({last['label']})",
                        "value": f"{num(last['kwh'])} kWh",
                        "note": (money(last["cost"]) + f" · {num(last['kwhDia'], 1)} kWh/dia")
                        if last["cost"] and last["kwhDia"] else None})
        comdia = [m["kwhDia"] for m in monthly[-12:] if m["kwhDia"]]
        if comdia:
            summary.append({"label": "Média 12 ciclos",
                            "value": f"{num(sum(comdia) / len(comdia), 1)} kWh/dia"})
        if last["preco"]:
            summary.append({"label": "Custo efetivo", "value": f"{num(last['preco'], 3)} R$/kWh",
                            "note": "fatura ÷ kWh, com impostos e encargos"})
    if ciclo:
        note = "projeção"
        if ciclo["faixa"]:
            note = (f"fatura estimada: {money(ciclo['faixa'][0], 0)}"
                    f"–{num(ciclo['faixa'][1])}")
        summary.append({"label": "Ciclo atual", "value": f"≈{num(ciclo['projecao'])} kWh",
                        "note": note})

    ciclos_cob = cobertura_ciclos(con, uc)
    curto = {m["label"]: m["curto"] for m in monthly}

    return {
        "uc": uc,
        "monthly": monthly, "daily": daily, "dailyStats": dstats,
        "hourlyProfile": hourly_profile, "hourlySeries": hourly_series, "discrepancy": disc,
        "billChange": conta, "cycle": ciclo, "goal": goal,
        "insights": [{"titulo": i["titulo"], "texto": i["texto"]} for i in insights],
        "highlights": highlights, "summary": summary,
        "coverage": cobertura(daily, hsum, disc, len(incompletos),
                              [c for c in ciclos_cob if not c["completo"]]),
        "cycleCoverage": [{**c, "curto": curto.get(c["mes"], c["mes"]),
                           "pct": round(c["kwh_armazenado"] / c["kwh_faturado"] * 100, 1)
                           if c["kwh_faturado"] else None} for c in ciclos_cob],
        "hourlyDays": len(hsum),
    }
