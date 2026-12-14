"""Regression coverage for report data and browser presentation."""

import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from copel import analysis, config, db, report

UC = "111111"
TODAY = datetime.date(2026, 10, 3)
CHROME = (shutil.which("google-chrome") or shutil.which("chromium")
          or shutil.which("chromium-browser"))
if not CHROME and Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome").exists():
    CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


class ReportTest(unittest.TestCase):
    def setUp(self):
        database = mock.patch.object(config, "DB_PATH", ":memory:")
        database.start()
        self.addCleanup(database.stop)
        goal = mock.patch.object(analysis, "META_PCT", 10)
        goal.start()
        self.addCleanup(goal.stop)
        self.con = db.connect(config.DB_PATH)
        self.addCleanup(self.con.close)

    def month(self, kwh=300, cost="R$ 300,00", month=9, uc=UC):
        self.con.execute(
            "INSERT INTO consumo (uc,mes_referencia,ano,mes,consumo_kwh,"
            "valor_fatura,data_inicio,data_fim) VALUES (?,?,?,?,?,?,?,?)",
            (uc, f"{month:02d}/2026", 2026, month, kwh, cost,
             f"01/{month:02d}/2026", f"30/{month:02d}/2026"))

    def day(self, date, kwh, uc=UC):
        self.con.execute("INSERT INTO consumo_dia (uc,data,consumo_kwh) VALUES (?,?,?)",
                         (uc, date, kwh))

    def hours(self, date, values):
        for hour, value in enumerate(values):
            self.con.execute(
                "INSERT INTO consumo_hora (uc,data,hora,consumo_kwh) VALUES (?,?,?,?)",
                (UC, date, f"{hour:02d}:00:00", value))

    def payload(self, uc=UC):
        return report.report_uc(self.con, uc, as_of=TODAY)

    def test_missing_daily_dates_keep_their_calendar_positions(self):
        self.day("2026-09-01", 10)
        self.day("2026-09-03", 0)
        payload = self.payload()
        self.assertEqual(payload["daily"], [
            {"data": "2026-09-01", "label": "01/09", "kwh": 10},
            {"data": "2026-09-02", "label": "02/09", "kwh": None},
            {"data": "2026-09-03", "label": "03/09", "kwh": 0},
        ])
        self.assertIn("Diário: 2 dias armazenados", payload["coverage"][0])
        self.assertIn("1 dia(s) sem leitura", payload["coverage"][0])

    def test_missing_whole_hourly_days_are_null_not_compressed(self):
        self.hours("2026-09-01", [1] * 24)
        self.hours("2026-09-03", [1] * 24)
        payload = self.payload()
        self.assertEqual(len(payload["hourlySeries"]), 72)
        self.assertEqual(payload["hourlySeries"][24], {"t": "02/09/2026 00:00", "kwh": None})
        self.assertTrue(all(p["kwh"] is None for p in payload["hourlySeries"][24:48]))
        self.assertEqual(payload["hourlyDays"], 2)
        self.assertEqual(payload["hourlyProfile"], [1] * 24)

    def test_unobserved_profile_hours_are_null_but_measured_zero_is_zero(self):
        self.hours("2026-09-01", [1] * 6 + [0] + [1] * 5 + [0] * 12)
        payload = self.payload()
        self.assertEqual(payload["hourlyProfile"][6], 0)
        self.assertEqual(payload["hourlyProfile"][12:], [None] * 12)
        self.assertTrue(all(p["kwh"] is None for p in payload["hourlySeries"][12:]))

    def test_missing_hour_inside_a_day_keeps_its_position(self):
        self.hours("2026-09-01", [1] * 24)
        self.con.execute("DELETE FROM consumo_hora WHERE hora = '06:00:00'")
        payload = self.payload()
        self.assertEqual(len(payload["hourlySeries"]), 24)
        self.assertIsNone(payload["hourlySeries"][6]["kwh"])
        self.assertEqual(payload["hourlySeries"][7]["kwh"], 1)
        self.assertEqual(payload["discrepancy"], [])

    def test_all_null_hourly_readings_do_not_crash_or_become_zero(self):
        self.hours("2026-09-01", [None] * 24)
        payload = self.payload()
        self.assertEqual(payload["hourlyProfile"], [None] * 24)
        self.assertTrue(all(p["kwh"] is None for p in payload["hourlySeries"]))
        self.assertEqual(payload["discrepancy"], [])

    def test_zero_weekday_baseline_does_not_crash_or_invent_percentages(self):
        for weekend in (0, 10):
            with self.subTest(weekend=weekend):
                self.con.execute("DELETE FROM consumo_dia")
                for offset in range(14):
                    day = datetime.date(2026, 9, 14) + datetime.timedelta(days=offset)
                    self.day(day.isoformat(), weekend if day.weekday() >= 5 else 0)
                insight = next(i for i in self.payload()["insights"] if i["titulo"] == "Padrão semanal")
                self.assertIn("média dos dias úteis é zero", insight["texto"])
                self.assertNotIn("%", insight["texto"])

    def test_missing_latest_consumption_preserves_independent_bill_amount(self):
        for with_history in (False, True):
            with self.subTest(with_history=with_history):
                self.con.execute("DELETE FROM consumo")
                if with_history:
                    self.month(month=8)
                self.month(kwh=None, cost="R$ 100,00")
                card = self.payload()["summary"][0]
                self.assertEqual(card["value"], "Não informado")
                self.assertEqual(card["note"], "R$ 100,00")

    def test_zero_monthly_values_are_not_missing(self):
        self.month(kwh=0, cost="R$ 0,00")
        payload = self.payload()
        self.assertEqual(payload["monthly"][0]["cost"], 0)
        self.assertEqual(payload["monthly"][0]["kwhDia"], 0)
        self.assertIsNone(payload["monthly"][0]["preco"])
        self.assertEqual(payload["summary"][0]["value"], "0 kWh")
        self.assertEqual(payload["summary"][0]["note"], "R$ 0,00 · 0,0 kWh/dia")

    def test_allowance_and_data_cutoff_are_not_displaced_by_other_highlights(self):
        self.month(month=8)
        self.month(kwh=330)
        for offset in range(14):
            day = TODAY - datetime.timedelta(days=13 - offset)
            self.day(day.isoformat(), 10)
        payload = self.payload()
        self.assertEqual(payload["highlights"][0], payload["goal"]["destaque"])
        self.assertIn("Cota a partir de amanhã", [c["label"] for c in payload["summary"]])
        self.assertNotIn("Período", [c["label"] for c in payload["summary"]])
        self.assertIn("Diário até 03/10/2026 (0 dia(s) de atraso)", payload["freshness"])
        self.assertFalse(payload["stale"])

    @unittest.skipUnless(CHROME and shutil.which("node"), "Chrome and Node are required for browser tests")
    def test_browser_presentation(self):
        self.month(month=8)
        self.month(kwh=200, cost="R$ 250,12")
        self.day("2026-09-28", 12)
        self.day("2026-10-01", 10)
        self.day("2026-10-03", 0)
        self.hours("2026-10-01", [1] * 12 + [0] * 12)
        self.hours("2026-10-03", [1] * 24)
        self.month(kwh=0, cost="R$ 0,00", uc="222222")
        with tempfile.TemporaryDirectory() as tmp:
            payload = os.path.join(tmp, "payload.json")
            with open(payload, "w") as f:
                json.dump({"generated": "03/10/2026 12:00",
                           "ucs": [self.payload(), self.payload("222222")]}, f)
            result = subprocess.run(
                ["node", str(Path(__file__).with_name("test_report_browser.js")), CHROME, payload],
                capture_output=True, text=True, check=False,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(shutil.which("node"), "Node is required for PDF layout tests")
    def test_pdf_layout(self):
        result = subprocess.run(
            ["node", "--test", str(Path(__file__).with_name("test_report_pdf.js"))],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
