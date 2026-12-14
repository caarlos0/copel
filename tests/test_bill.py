"""Tests for the monthly bill payload and command."""

import contextlib
import datetime
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from copel import bill, cli, config, db

UC = "111111"


class FixedDate(datetime.date):
    @classmethod
    def today(cls):
        return cls(2026, 1, 20)


class FakeCopel:
    _uc = UC


def run(fn, *args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn(*args)
    return buf.getvalue()


class BillTest(unittest.TestCase):
    def setUp(self):
        clock = mock.patch("copel.analysis.datetime.date", FixedDate)
        clock.start()
        self.addCleanup(clock.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        old = config.DB_PATH
        self.addCleanup(lambda: setattr(config, "DB_PATH", old))
        config.DB_PATH = os.path.join(self.tmp.name, "test.db")
        self.con = db.connect(config.DB_PATH)
        self.addCleanup(self.con.close)
        self.con.execute(
            "INSERT INTO consumo (uc, mes_referencia, ano, mes, consumo_kwh, "
            "valor_fatura, data_inicio, data_fim) VALUES (?,?,?,?,?,?,?,?)",
            (UC, "01/2026", 2026, 1, 300.0, "R$ 240,00", "20/12/2025", "18/01/2026"),
        )
        for data, kwh in (
            ("2025-12-19", 99.0),
            ("2025-12-20", 10.0),
            ("2026-01-18", 20.0),
            ("2026-01-19", 99.0),
        ):
            self.con.execute(
                "INSERT INTO consumo_dia (uc, data, consumo_kwh) VALUES (?,?,?)",
                (UC, data, kwh),
            )
        for hour in range(24):
            self.con.execute(
                "INSERT INTO consumo_hora (uc, data, hora, consumo_kwh) VALUES (?,?,?,?)",
                (UC, "2025-12-20", f"{hour:02d}:00:00", 1.0),
            )
        self.con.commit()

    def test_payload_uses_the_billing_period_not_the_calendar_month(self):
        flags = {
            "2025-12": {"name": "Amarela", "additional": 18.85},
            "2026-01": {"name": "Verde", "additional": 0.0},
            "2026-02": {"name": "Vermelha P1", "additional": 44.63},
        }
        payload = bill.bill_uc(self.con, UC, flags)
        (cycle,) = payload["bills"]
        self.assertEqual(cycle["period"], "20/12/2025 – 18/01/2026")
        self.assertEqual(cycle["days"], 30)
        self.assertEqual(cycle["dailyDays"], 2)
        self.assertEqual(cycle["daily"][0], {
            "data": "2025-12-20", "label": "20/12", "kwh": 10.0,
        })
        self.assertEqual(cycle["daily"][-1], {
            "data": "2026-01-18", "label": "18/01", "kwh": 20.0,
        })
        self.assertEqual(cycle["hourlyDays"], 1)
        self.assertEqual(cycle["price"], 0.8)
        self.assertEqual(cycle["flags"]["items"], [
            {"name": "Amarela", "additional": 18.85, "start": "2025-12-20",
             "end": "2025-12-31", "days": 12},
            {"name": "Verde", "additional": 0.0, "start": "2026-01-01",
             "end": "2026-01-18", "days": 18},
        ])
        self.assertEqual(payload["current"]["reference"], "atual")
        self.assertEqual(payload["current"]["dailyDays"], 1)
        self.assertEqual(payload["current"]["cards"][0]["value"], "99 kWh")
        self.assertIn("Fatura estimada",
                      [card["label"] for card in payload["current"]["cards"]])
        estimated = next(card for card in payload["current"]["cards"]
                         if card["label"] == "Fatura estimada")
        self.assertEqual(estimated["value"], "≈R$ 2.455")
        self.assertEqual(payload["current"]["projection"]["estimated"][-1], 3069.0)
        self.assertEqual(payload["current"]["projection"]["real"][:2], [99.0, None])
        self.assertEqual(payload["current"]["elapsed"], 2)
        self.assertEqual(payload["current"]["flags"]["items"], [
            {"name": "Verde", "additional": 0.0, "start": "2026-01-19",
             "end": "2026-01-31", "days": 13},
            {"name": "Vermelha P1", "additional": 44.63, "start": "2026-02-01",
             "end": "2026-02-18", "days": 18},
        ])

    def test_expired_cycle_is_not_offered_as_current(self):
        payload = bill.bill_uc(self.con, UC, as_of=datetime.date(2026, 2, 19))
        self.assertIsNone(payload["current"])
        self.assertEqual(len(payload["bills"]), 1)

    def test_command_embeds_the_selector_and_bill_data(self):
        out = os.path.join(self.tmp.name, "bill.html")
        old_argv = sys.argv
        self.addCleanup(lambda: setattr(sys, "argv", old_argv))
        sys.argv = ["copel", "bill", out]
        with mock.patch("copel.aneel.load_flags", return_value=({}, None)):
            self.assertIn("1 faturas", run(cli.cmd_bill, FakeCopel()))
        with open(out) as f:
            html = f.read()
        payload = json.loads(html.split("const DATA = ", 1)[1].split(";\n", 1)[0])
        self.assertEqual(payload["ucs"][0]["bills"][0]["reference"], "01/2026")
        self.assertEqual(payload["ucs"][0]["current"]["label"], "Ciclo atual")
        self.assertIn('<select id="reference">', html)
        self.assertIn('params.set("mes", reference)', html)
        self.assertIn('id="pdf"', html)
        self.assertIn("buildBillPDF(unit, entry, DATA.generated, billStats(entry))", html)
        self.assertIn("function buildBillPDF(", html)
        self.assertNotIn("__PDF_SCRIPT__", html)
        self.assertNotIn("html2pdf", html)
        self.assertNotIn("window.print()", html)

    def test_empty_database_does_not_write_a_page(self):
        config.DB_PATH = os.path.join(self.tmp.name, "empty.db")
        out = os.path.join(self.tmp.name, "empty.html")
        old_argv = sys.argv
        self.addCleanup(lambda: setattr(sys, "argv", old_argv))
        sys.argv = ["copel", "bill", out]
        self.assertIn("rode 'sync' primeiro", run(cli.cmd_bill, FakeCopel()))
        self.assertFalse(os.path.exists(out))

    @unittest.skipUnless(shutil.which("node"), "Node is required for PDF layout tests")
    def test_pdf_layout(self):
        result = subprocess.run(
            ["node", "--test", os.path.join(os.path.dirname(__file__), "test_bill_pdf.js")],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
