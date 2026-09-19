#!/usr/bin/env python3
"""Tests for the multi-UC contract: every command must keep consumer units
apart. Stdlib only, no network -- everything runs off a seeded SQLite file.

    python3 -m unittest discover -v
"""

import contextlib
import csv
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.abspath(__file__))


def _import_copel():
    """Import copel.py without running it, so the module's own .env and db
    path can be pointed somewhere harmless."""
    spec = importlib.util.spec_from_file_location("copel", os.path.join(ROOT, "copel.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


copel = _import_copel()

A, B = "111111", "222222"  # A has hourly data, B does not


class FakeCopel:
    """Stands in for Copel without a login. `_uc` mirrors UC= in .env."""

    def __init__(self, uc=None, account=(A, B)):
        self._uc = uc
        self._account = account

    def ucs(self):
        return [{"numUC": u} for u in self._account]

    all_ucs = copel.Copel.all_ucs

    def consumo_history(self, uc):
        return [{"mesReferencia": "01/2026", "consumoTotalMes": 100.0 if uc == A else 200.0,
                 "valorFatura": "R$ 150,00", "dataInicioFaturamento": "05/01/2026",
                 "dataFimFaturamento": "03/02/2026", "consumoDia": []}]


def seed(db_path):
    copel.DB_PATH = db_path
    con = copel.db_connect()
    for uc, kwh in ((A, 100.0), (B, 200.0)):
        con.execute("INSERT INTO consumo (uc, mes_referencia, ano, mes, consumo_kwh,"
                    " valor_fatura, data_inicio, data_fim, dias, raw_json, updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,datetime('now'))",
                    (uc, "01/2026", 2026, 1, kwh, "R$ 150,00",
                     "05/01/2026", "03/02/2026", 30, "{}"))
        con.execute("INSERT INTO consumo_dia (uc, data, consumo_kwh, updated_at)"
                    " VALUES (?,?,?,datetime('now'))", (uc, "2026-01-10", kwh))
    for h in range(24):  # only A reports hourly
        con.execute("INSERT INTO consumo_hora (uc, data, hora, consumo_kwh, updated_at)"
                    " VALUES (?,?,?,?,datetime('now'))", (A, "2026-01-10", f"{h:02d}:00:00", 1.0))
    con.commit()
    return con


def run(fn, *args):
    """Call a cmd_* function and give back what it printed."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn(*args)
    return buf.getvalue()


class MultiUCTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._db_path = copel.DB_PATH
        self.addCleanup(lambda: setattr(copel, "DB_PATH", self._db_path))
        self.con = seed(os.path.join(self.tmp.name, "test.sqlite"))
        self.addCleanup(self.con.close)

    def test_stored_ucs_lists_every_uc_but_honours_a_pinned_one(self):
        self.assertEqual(copel._stored_ucs(None, self.con), [A, B])
        self.assertEqual(copel._stored_ucs(FakeCopel(), self.con), [A, B])
        self.assertEqual(copel._stored_ucs(FakeCopel(uc=B), self.con), [B])

    def test_report_payload_is_scoped_to_one_uc(self):
        a, b = copel._report_uc(self.con, A), copel._report_uc(self.con, B)
        self.assertEqual([m["kwh"] for m in a["monthly"]], [100.0])
        self.assertEqual([m["kwh"] for m in b["monthly"]], [200.0])
        self.assertEqual([d["kwh"] for d in a["daily"]], [100.0])
        self.assertEqual([d["kwh"] for d in b["daily"]], [200.0])
        self.assertEqual(len(a["hourlySeries"]), 24)
        self.assertEqual(b["hourlySeries"], [], "B has no hourly rows")
        self.assertEqual(b["hourlyDays"], 0)

    def test_report_embeds_every_uc_and_marks_the_selector(self):
        out = os.path.join(self.tmp.name, "r.html")
        sys.argv = ["copel.py", "report", out]
        run(copel.cmd_report, FakeCopel())
        with open(out) as f:
            html = f.read()
        payload = json.loads(html.split("const DATA = ", 1)[1].split(";\n", 1)[0])
        self.assertEqual([u["uc"] for u in payload["ucs"]], [A, B])
        # the listener itself must fall back: an unknown or empty hash (Back out
        # of a selection) has to re-render, not leave the view on the old UC.
        # Scoped to the listener line, because the initial select() call carries
        # the same fallback and would satisfy a whole-file search on its own.
        listener = next(l for l in html.splitlines() if "hashchange" in l)
        self.assertIn("fromHash() || DATA.ucs[0]", listener, listener)

    def test_dia_prints_one_block_per_uc_and_never_sums_them(self):
        out = run(copel.cmd_dia, FakeCopel())
        self.assertIn(f"UC {A}", out)
        self.assertIn(f"UC {B}", out)
        self.assertIn("1 dias, 100 kWh no total", out)
        self.assertIn("1 dias, 200 kWh no total", out)
        self.assertNotIn("300 kWh", out, "the two UCs were summed together")

    def test_dia_honours_a_pinned_uc(self):
        out = run(copel.cmd_dia, FakeCopel(uc=B))
        self.assertIn(f"UC {B}", out)
        self.assertNotIn(f"UC {A}", out)

    def test_csv_leads_with_a_uc_column_covering_both_units(self):
        rows = list(csv.reader(io.StringIO(run(copel.cmd_csv, FakeCopel()))))
        self.assertEqual(rows[0][0], "uc")
        self.assertEqual([r[0] for r in rows[1:]], [A, B])

    def test_json_is_a_list_holding_every_uc(self):
        out = json.loads(run(copel.cmd_json, FakeCopel()))
        self.assertIsInstance(out, list)
        self.assertEqual([e["uc"] for e in out], [A, B])

    def test_all_ucs_is_stable_and_never_collapses_to_one(self):
        c = FakeCopel()
        self.assertEqual(c.all_ucs(), [A, B])
        self.assertEqual(c.all_ucs(), [A, B], "a cached first UC collapsed the account")
        self.assertEqual(FakeCopel(uc=A).all_ucs(), [A])

    def test_empty_db_reports_nothing_rather_than_crashing(self):
        copel.DB_PATH = os.path.join(self.tmp.name, "empty.sqlite")
        sys.argv = ["copel.py", "report", os.path.join(self.tmp.name, "empty.html")]
        self.assertIn("rode 'sync' primeiro", run(copel.cmd_report, FakeCopel()))
        self.assertIn("rode 'sync' primeiro", run(copel.cmd_dia, FakeCopel()))


if __name__ == "__main__":
    unittest.main()
