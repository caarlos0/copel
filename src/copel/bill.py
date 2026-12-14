"""Builds monthly bill payloads and renders them into the HTML template."""

import contextlib
import datetime
import json
import os

from . import aneel
from .analysis import ciclo_atual
from .db import connect, stored_ucs
from .fmt import dd_mm_yyyy, iso_date, parse_brl, to_date
from .report import daily_series, hourly_days

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bill.html")
PDF_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bill_pdf.js")
PDF_SHARED = os.path.join(os.path.dirname(TEMPLATE), "pdf.js")


def render(payload):
    """Embed the payload in the template."""
    with open(TEMPLATE) as template, open(PDF_SHARED) as shared, open(PDF_SCRIPT) as script:
        return (template.read()
                .replace("__PDF_SCRIPT__", shared.read() + "\n" + script.read())
                .replace("__PAYLOAD__", json.dumps(payload, ensure_ascii=False)))


def write(db_path, out_path, flags_path, uc=None):
    """Build the bill page from the database at `db_path` and write it to
    `out_path`, for `uc` or every stored UC. ANEEL's tariff flags are refreshed
    into the `flags_path` cache. Returns (per-UC payloads, flags warning), or
    (None, None) without writing when there are no bills yet."""
    with contextlib.closing(connect(db_path)) as con:
        stored = [uc] if uc else stored_ucs(None, con)
        if not any(con.execute("SELECT 1 FROM consumo WHERE uc = ? LIMIT 1", (u,)).fetchone()
                   for u in stored):
            return None, None
        flags, warning = aneel.load_flags(flags_path)
        ucs = [bill_uc(con, u, flags) for u in stored]
    ucs = [u for u in ucs if u["bills"]]
    payload = {
        "generated": datetime.datetime.now().strftime("%d/%m/%Y %H:%M"),
        "ucs": ucs,
    }
    with open(out_path, "w") as f:
        f.write(render(payload))
    return ucs, warning


def _period_series(con, uc, start, end):
    first, last = to_date(start), to_date(end)
    days = (last - first).days + 1
    stored = {
        data: consumption
        for data, consumption in con.execute(
            "SELECT data, consumo_kwh FROM consumo_dia "
            "WHERE uc = ? AND data BETWEEN ? AND ? AND consumo_kwh IS NOT NULL",
            (uc, start, end),
        )
    }
    daily = daily_series(stored, start, end)
    hourly = hourly_days(con.execute(
        "SELECT data, hora, consumo_kwh, source FROM consumo_hora "
        "WHERE uc = ? AND data BETWEEN ? AND ? ORDER BY data, hora",
        (uc, start, end),
    ))
    return daily, hourly, days


def _period_flags(start, end, flags):
    if not (start and end and flags):
        return {"items": [], "missing": []}

    first, last = to_date(start), to_date(end)
    matched = []
    missing = []
    for offset in range((last - first).days + 1):
        date = first + datetime.timedelta(days=offset)
        month = date.strftime("%Y-%m")
        flag = flags.get(month)
        if flag:
            if (matched
                    and matched[-1]["name"] == flag["name"]
                    and matched[-1]["additional"] == flag["additional"]
                    and to_date(matched[-1]["end"]) + datetime.timedelta(days=1) == date):
                matched[-1]["end"] = date.isoformat()
                matched[-1]["days"] += 1
            else:
                matched.append({
                    "name": flag["name"],
                    "additional": flag["additional"],
                    "start": date.isoformat(),
                    "end": date.isoformat(),
                    "days": 1,
                })
        else:
            if (missing
                    and to_date(missing[-1]["end"]) + datetime.timedelta(days=1) == date):
                missing[-1]["end"] = date.isoformat()
                missing[-1]["days"] += 1
            else:
                missing.append({"start": date.isoformat(), "end": date.isoformat(), "days": 1})
    return {"items": matched, "missing": missing}


def bill_uc(con, uc, flags=None, as_of=None):
    """Bills and the daily/hourly rows that fall inside each billing period."""
    flags = flags or {}
    bills = []
    monthly = []
    rows = list(con.execute(
        "SELECT mes_referencia, ano, mes, consumo_kwh, valor_fatura, data_inicio, data_fim "
        "FROM consumo WHERE uc = ? ORDER BY ano, mes",
        (uc,),
    ))
    for reference, year, month, kwh, value, start, end in rows:
        if start and not end and not value:
            continue
        start = iso_date(start) if start else None
        end = iso_date(end) if end else None
        daily = []
        hourly = []
        days = None

        if start and end:
            daily, hourly, days = _period_series(con, uc, start, end)

        cost = parse_brl(value)
        monthly.append({
            "label": reference,
            "ano": year,
            "mes": month,
            "kwh": kwh,
            "cost": cost,
            "inicio": start,
            "fim": end,
            "dias": days,
            "kwhDia": round(kwh / days, 2) if kwh and days else None,
            "preco": round(cost / kwh, 4) if cost is not None and kwh else None,
        })
        bills.append({
            "kind": "bill",
            "reference": reference,
            "label": reference,
            "year": year,
            "month": month,
            "kwh": kwh,
            "cost": cost,
            "price": round(cost / kwh, 4) if cost is not None and kwh else None,
            "start": start,
            "end": end,
            "period": (
                f"{dd_mm_yyyy(start)} – {dd_mm_yyyy(end)}"
                if start and end else "período não informado"
            ),
            "days": days,
            "daily": daily,
            "dailyDays": sum(day["kwh"] is not None for day in daily),
            "hourly": hourly,
            "hourlyDays": len(hourly),
            "flags": _period_flags(start, end, flags),
        })
    bills.reverse()

    stored_daily = [
        {"data": data, "kwh": kwh}
        for data, kwh in con.execute(
            "SELECT data, consumo_kwh FROM consumo_dia "
            "WHERE uc = ? AND consumo_kwh IS NOT NULL ORDER BY data",
            (uc,),
        )
    ]
    cycle = ciclo_atual(monthly, stored_daily, as_of)
    current = None
    if cycle:
        daily, hourly, days = _period_series(con, uc, cycle["inicio"], cycle["fim"])
        current = {
            "kind": "current",
            "reference": "atual",
            "label": "Ciclo atual",
            "period": f"{dd_mm_yyyy(cycle['inicio'])} – {dd_mm_yyyy(cycle['fim'])}",
            "days": days,
            "elapsed": days - cycle["restantes"],
            "daily": daily,
            "dailyDays": sum(day["kwh"] is not None for day in daily),
            "hourly": hourly,
            "hourlyDays": len(hourly),
            "flags": _period_flags(cycle["inicio"], cycle["fim"], flags),
            "cards": cycle["cards"],
            "text": cycle["texto"],
            "notes": cycle["notas"],
            "projection": {
                "labels": cycle["labels"],
                "real": cycle["real"],
                "estimated": cycle["proj"],
            },
        }
    return {"uc": uc, "current": current, "bills": bills}
