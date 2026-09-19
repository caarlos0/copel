"""Builds the report payload and renders it into the HTML template."""

import json
import os

from .analysis import (ano_anterior, ciclo_atual, cobertura, custo_tendencia,
                       dias_atipicos, meta, perfil_semana, tendencia,
                       variacao_conta)
from .fmt import MESES, dd_mm, iso_date, money, num, parse_brl, to_date

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "report.html")


def render(payload):
    """Embed the payload in the template."""
    with open(TEMPLATE) as f:
        return f.read().replace("__PAYLOAD__", json.dumps(payload, ensure_ascii=False))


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

    prof, cnt = [0.0] * 24, [0] * 24
    for _, hora, k in hourly_rows:
        h = int(hora[:2])
        prof[h] += k or 0
        cnt[h] += 1
    hourly_profile = [round(prof[i] / cnt[i], 3) if cnt[i] else 0 for i in range(24)]
    hourly_series = [{"t": f"{dd_mm(d)} {hora[:5]}", "kwh": k} for d, hora, k in hourly_rows]
    disc = [{"data": d["data"], "label": d["label"], "daily": d["kwh"], "hourly": hsum[d["data"]]}
            for d in daily if d["data"] in hsum]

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
        summary.append({"label": "Ciclo atual", "value": f"{num(ciclo['projecao'])} kWh",
                        "note": "projeção"})

    return {
        "uc": uc,
        "monthly": monthly, "daily": daily, "dailyStats": dstats,
        "hourlyProfile": hourly_profile, "hourlySeries": hourly_series, "discrepancy": disc,
        "billChange": conta, "cycle": ciclo, "goal": goal,
        "insights": [{"titulo": i["titulo"], "texto": i["texto"]} for i in insights],
        "highlights": highlights, "summary": summary,
        "coverage": cobertura(daily, hsum, disc),
        "hourlyDays": len(hsum),
    }
