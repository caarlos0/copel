"""Tests for the report's arithmetic on shapes seen in real data."""

import datetime
import itertools
import os
import tempfile
import unittest

from copel import analysis, config, db, report

UC = "111111"


def month(ano, mes, preco):
    return {"label": f"{mes:02d}/{ano}", "ano": ano, "mes": mes, "preco": preco}


class HourlyTruncationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        old = config.DB_PATH
        self.addCleanup(lambda: setattr(config, "DB_PATH", old))
        config.DB_PATH = os.path.join(tmp.name, "t.db")
        self.con = db.connect()
        self.addCleanup(self.con.close)
        # a complete day with a solar-covered midday, and a day the feed cut at 12h
        full = [1.0] * 24
        full[12] = 0.0
        cut = [2.0] * 12 + [0.0] * 12
        for data, hours, daily in (("2026-09-01", full, 69.0), ("2026-09-02", cut, 48.0)):
            for h, k in enumerate(hours):
                self.con.execute("INSERT INTO consumo_hora (uc, data, hora, consumo_kwh) "
                                 "VALUES (?,?,?,?)", (UC, data, f"{h:02d}:00:00", k))
            self.con.execute("INSERT INTO consumo_dia (uc, data, consumo_kwh) VALUES (?,?,?)",
                             (UC, data, daily))
        self.p = report.report_uc(self.con, UC)

    def test_cut_off_hours_are_missing_not_zero(self):
        series = [s["kwh"] for s in self.p["hourlySeries"]]
        self.assertEqual(series[24:36], [2.0] * 12)
        self.assertEqual(series[36:], [None] * 12, series[36:])

    def test_profile_averages_only_reported_hours(self):
        prof = self.p["hourlyProfile"]
        self.assertEqual(prof[0], 1.5, prof)   # both days reported
        self.assertEqual(prof[20], 1.0, prof)  # only the complete day reported
        self.assertEqual(prof[12], 0.0, prof)  # midday solar zero is real

    def test_discrepancy_uses_complete_days_only(self):
        self.assertEqual([d["data"] for d in self.p["discrepancy"]], ["2026-09-01"])
        ratio = next(c for c in self.p["coverage"] if "somatório horário" in c)
        self.assertIn("~33%", ratio)
        self.assertTrue(any("1 dia(s) com o feed cortado" in c for c in self.p["coverage"]),
                        self.p["coverage"])


class CustoTendenciaTest(unittest.TestCase):
    def test_compares_the_same_month_a_year_earlier_across_gaps(self):
        monthly = [month(2025, 9, 0.5), month(2025, 10, None)]
        monthly += [month(2025, m, 0.6) for m in (11, 12)]
        monthly += [month(2026, m, 0.8) for m in range(1, 9)] + [month(2026, 9, 1.0)]
        t = analysis.custo_tendencia(monthly)
        self.assertIsNotNone(t)
        self.assertIn("0,500 R$/kWh em 09/2025", t["texto"])
        self.assertIn("+100,0% em 12 meses", t["texto"])

    def test_needs_the_same_month_last_year(self):
        self.assertIsNone(analysis.custo_tendencia([month(2026, m, 0.8) for m in range(1, 10)]))


if __name__ == "__main__":
    unittest.main()


class BackfillWalkTest(unittest.TestCase):
    """The daily backfill must discover Copel's window instead of assuming it:
    walk back from the current month, stop once it is refused repeatedly."""

    def test_walks_back_from_current_month(self):
        got = list(itertools.islice(db.past_cycles(datetime.date(2026, 2, 15)), 4))
        self.assertEqual(got, [(2, 2026), (1, 2026), (12, 2025), (11, 2025)])

    def test_stops_at_the_oldest_reference_the_app_offers(self):
        got = list(db.past_cycles(datetime.date(2016, 11, 5)))
        self.assertEqual(got, [(11, 2016), (10, 2016), (9, 2016)])
