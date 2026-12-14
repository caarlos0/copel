"""Tests for the report's arithmetic on shapes seen in real data."""

import datetime
import itertools
import os
import tempfile
import unittest
from unittest import mock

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
        self.con = db.connect(config.DB_PATH)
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


class NextBillEstimateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        old = config.DB_PATH
        self.addCleanup(lambda: setattr(config, "DB_PATH", old))
        config.DB_PATH = os.path.join(tmp.name, "t.db")
        self.con = db.connect(config.DB_PATH)
        self.addCleanup(self.con.close)

        for mes, kwh, value, inicio, fim in (
                (7, 100.0, "R$ 100,00", "01/07/2026", "30/07/2026"),
                (8, 100.0, "R$ 120,00", "31/07/2026", "29/08/2026"),
                (9, 100.0, "R$ 110,00", "01/09/2026", "30/09/2026")):
            self.con.execute(
                "INSERT INTO consumo (uc, mes_referencia, ano, mes, consumo_kwh, "
                "valor_fatura, data_inicio, data_fim) VALUES (?,?,?,?,?,?,?,?)",
                (UC, f"{mes:02d}/2026", 2026, mes, kwh, value, inicio, fim))
        for day in range(1, 6):
            self.con.execute(
                "INSERT INTO consumo_dia (uc, data, consumo_kwh) VALUES (?,?,?)",
                (UC, f"2026-10-{day:02d}", 10.0))

    def test_summary_surfaces_the_projected_invoice_range(self):
        payload = report.report_uc(self.con, UC, as_of=datetime.date(2026, 10, 5))
        self.assertEqual(payload["cycle"]["projecao"], 300.0)
        self.assertEqual(payload["cycle"]["faixa"], [300.0, 360.0])
        self.assertEqual(payload["summary"][0]["label"], "Ciclo atual")
        current = next(c for c in payload["summary"] if c["label"] == "Ciclo atual")
        self.assertEqual(current["value"], "≈300 kWh")
        self.assertEqual(current["note"], "fatura estimada: R$ 300–360")
        self.assertIn("Fatura estimada em R$ 300–360",
                      payload["cycle"]["destaque"])

    def test_usage_projection_remains_when_invoice_history_has_no_value(self):
        self.con.execute("UPDATE consumo SET valor_fatura = NULL")
        payload = report.report_uc(self.con, UC, as_of=datetime.date(2026, 10, 5))
        self.assertIsNone(payload["cycle"]["faixa"])
        current = next(c for c in payload["summary"] if c["label"] == "Ciclo atual")
        self.assertEqual(current, {
            "label": "Ciclo atual",
            "value": "≈300 kWh",
            "note": "projeção",
        })


class CurrentCycleTest(unittest.TestCase):
    def setUp(self):
        self.monthly = [{"label": "09/2026", "fim": "2026-09-30",
                         "kwh": 300, "preco": 1}]
        self.today = datetime.date(2026, 10, 3)
        goal = mock.patch.object(analysis, "META_PCT", 10)
        goal.start()
        self.addCleanup(goal.stop)

    def test_lagged_readings_use_calendar_time_for_the_allowance(self):
        cycle = analysis.ciclo_atual(
            self.monthly, [{"data": "2026-10-01", "kwh": 10}], self.today)
        self.assertEqual(cycle["restantes"], 27)
        self.assertEqual(cycle["semMedicao"], 2)
        self.assertEqual(cycle["estimatedToDate"], 30)
        self.assertEqual(cycle["measuredThrough"], "2026-10-01")
        self.assertIn("leituras até 01/10/2026", cycle["texto"])
        self.assertEqual(analysis.meta(cycle)["cota"], 8.89)
        self.assertIn("estimados até 03/10/2026", analysis.meta(cycle)["texto"])

    def test_expired_and_not_yet_started_cycles_are_not_current(self):
        daily = [{"data": "2026-10-01", "kwh": 10}]
        for today in (datetime.date(2026, 9, 30), datetime.date(2026, 10, 31)):
            with self.subTest(today=today):
                self.assertIsNone(analysis.ciclo_atual(self.monthly, daily, today))

    def test_last_cycle_day_has_no_forward_allowance(self):
        cycle = analysis.ciclo_atual(
            self.monthly, [{"data": "2026-10-30", "kwh": 10}],
            datetime.date(2026, 10, 30))
        self.assertEqual(cycle["restantes"], 0)
        self.assertIsNone(analysis.meta(cycle))

    def test_missing_readings_are_not_in_the_measured_accumulation(self):
        cycle = analysis.ciclo_atual(self.monthly, [
            {"data": "2026-10-01", "kwh": 10},
            {"data": "2026-10-03", "kwh": 10},
        ], self.today)
        self.assertEqual(cycle["medido"], 20)
        self.assertEqual(cycle["real"][:4], [10, None, 20, None])
        self.assertEqual(cycle["proj"][:4], [10, 20, 30, 40])
        self.assertEqual(cycle["estimatedToDate"], 30)

    def test_reported_zero_remains_measured_and_future_rows_are_excluded(self):
        cycle = analysis.ciclo_atual(self.monthly, [
            {"data": "2026-10-01", "kwh": 0},
            {"data": "2026-10-02", "kwh": 10},
            {"data": "2026-10-03", "kwh": 20},
            {"data": "2026-10-04", "kwh": 900},
        ], self.today)
        self.assertEqual(cycle["real"][:4], [0, 10, 30, None])
        self.assertEqual(cycle["projecao"], 300)
        self.assertEqual(cycle["semMedicao"], 0)


if __name__ == "__main__":
    unittest.main()


class CoberturaCiclosTest(unittest.TestCase):
    """Copel publishes a reading for only part of each cycle, so every closed
    cycle must be reconciled against its invoice: a partial one otherwise
    reads as a low month."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        old = config.DB_PATH
        self.addCleanup(lambda: setattr(config, "DB_PATH", old))
        config.DB_PATH = os.path.join(tmp.name, "t.db")
        self.con = db.connect(config.DB_PATH)
        self.addCleanup(self.con.close)

    def cycle(self, mes, ano, kwh, inicio, fim):
        self.con.execute(
            "INSERT INTO consumo (uc, mes_referencia, ano, mes, consumo_kwh, "
            "data_inicio, data_fim) VALUES (?,?,?,?,?,?,?)",
            (UC, f"{mes:02d}/{ano}", ano, mes, kwh, inicio, fim))

    def days(self, first_iso, n, kwh=10.0):
        d = datetime.date.fromisoformat(first_iso)
        for i in range(n):
            self.con.execute("INSERT INTO consumo_dia (uc, data, consumo_kwh) VALUES (?,?,?)",
                             (UC, (d + datetime.timedelta(days=i)).isoformat(), kwh))

    def test_partial_cycle_is_measured_against_the_invoice(self):
        self.cycle(1, 2020, 300.0, "25/12/2019", "23/01/2020")  # 30 days
        self.days("2020-01-02", 22)                             # 22 of them
        (c,) = db.cobertura_ciclos(self.con, UC)
        self.assertEqual((c["dias"], c["lidos"], c["faltando"]), (30, 22, 8))
        self.assertEqual((c["kwh_armazenado"], c["kwh_faturado"]), (220.0, 300.0))
        self.assertFalse(c["completo"])

    def test_complete_cycle_is_reported_as_complete(self):
        self.cycle(1, 2020, 300.0, "25/12/2019", "23/01/2020")
        self.days("2019-12-25", 30)
        (c,) = db.cobertura_ciclos(self.con, UC)
        self.assertTrue(c["completo"])
        self.assertEqual(c["faltando"], 0)

    def test_cycle_without_a_billed_total_is_skipped(self):
        self.con.execute(
            "INSERT INTO consumo (uc, mes_referencia, ano, mes, consumo_kwh, "
            "data_inicio, data_fim) VALUES (?,?,?,?,?,?,?)",
            (UC, "01/2020", 2020, 1, None, "25/12/2019", "23/01/2020"))
        self.days("2020-01-02", 22)
        self.assertEqual(db.cobertura_ciclos(self.con, UC), [])

    def test_never_captured_cycle_is_skipped(self):
        self.cycle(2, 2020, 300.0, "24/01/2020", "22/02/2020")
        self.assertEqual(db.cobertura_ciclos(self.con, UC), [])

    def test_open_cycle_is_not_reported_yet(self):
        hoje = datetime.date.today()
        ini = hoje - datetime.timedelta(days=10)
        fim = hoje + datetime.timedelta(days=10)
        self.cycle(hoje.month, hoje.year, 300.0,
                   ini.strftime("%d/%m/%Y"), fim.strftime("%d/%m/%Y"))
        self.days(ini.isoformat(), 3)
        self.assertEqual(db.cobertura_ciclos(self.con, UC), [])


class BackfillWalkTest(unittest.TestCase):
    """The daily backfill must discover Copel's window instead of assuming it:
    walk back from the current month, stop once it is refused repeatedly."""

    def test_walks_back_from_current_month(self):
        got = list(itertools.islice(db.past_cycles(datetime.date(2026, 2, 15)), 4))
        self.assertEqual(got, [(2, 2026), (1, 2026), (12, 2025), (11, 2025)])

    def test_stops_at_the_oldest_reference_the_app_offers(self):
        got = list(db.past_cycles(datetime.date(2016, 11, 5)))
        self.assertEqual(got, [(11, 2016), (10, 2016), (9, 2016)])
