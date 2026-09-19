"""pt-BR formatting, and the date shapes the API and the db speak."""

import calendar
import datetime

MESES = ("jan", "fev", "mar", "abr", "mai", "jun",
         "jul", "ago", "set", "out", "nov", "dez")


def num(x, dec=0):
    """1234.5 -> '1.234,5' (pt-BR)."""
    return f"{x:,.{dec}f}".translate(str.maketrans({",": ".", ".": ","}))


def money(x, dec=2):
    return "R$ " + num(x, dec)


def money_signed(x, dec=2):
    return ("+" if x >= 0 else "-") + "R$ " + num(abs(x), dec)


def pct_signed(x, dec=1):
    return ("+" if x >= 0 else "") + num(x, dec) + "%"


def to_date(iso):
    return datetime.date(*(int(v) for v in iso.split("-")))


def dd_mm(iso):
    y, m, d = iso.split("-")
    return f"{d}/{m}"


def dd_mm_yyyy(iso):
    y, m, d = iso.split("-")
    return f"{d}/{m}/{y}"


def next_month(d):
    """Same day of the next month, clamped to the month's length."""
    m, y = (1, d.year + 1) if d.month == 12 else (d.month + 1, d.year)
    return datetime.date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def quartiles(vals):
    def med(a):
        k = len(a)
        return a[k // 2] if k % 2 else (a[k // 2 - 1] + a[k // 2]) / 2

    s = sorted(vals)
    n = len(s)
    return med(s[:n // 2]), med(s), med(s[(n + 1) // 2:])


def mes_ano(mes_referencia):
    mes, ano = mes_referencia.split("/")
    return int(mes), int(ano)


def iso_date(ddmmyyyy):
    d, m, y = ddmmyyyy.split("/")
    return f"{y}-{m}-{d}"


def parse_brl(s):
    """'R$ 1.204,58' -> 1204.58"""
    if not s:
        return None
    x = s.replace("R$", "").strip().replace(".", "").replace(",", ".")
    try:
        return round(float(x), 2)
    except ValueError:
        return None
