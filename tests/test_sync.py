"""Regression coverage for the fresh nested consumption feed."""

import contextlib
import datetime
import io
import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from copel import api, bill, cli, config, db, report
from copel.errors import CopelError

UC, OTHER = "111111", "222222"
TODAY = datetime.date(2026, 10, 8)


class FixedDate(datetime.date):
    @classmethod
    def today(cls):
        return cls(TODAY.year, TODAY.month, TODAY.day)


def reading(day, hours=24, value=1):
    return {
        "dataRegistro": f"{day:02d}",
        "consumoTotalDia": hours * value,
        "consumoHora": [
            {"horaRegistro": f"{hour:02d}:00", "consumo": value}
            for hour in range(hours)
        ],
    }


def month(days=(), start="24/09/2026", end="", reference="10/2026"):
    return {
        "mesReferencia": reference,
        "consumoTotalMes": sum(d["consumoTotalDia"] for d in days),
        "valorFatura": "",
        "dataInicioFaturamento": start,
        "dataFimFaturamento": end,
        "consumoDia": list(days),
    }


class FreshFeedTest(unittest.TestCase):
    def setUp(self):
        clock = mock.patch("copel.api.datetime.date", FixedDate)
        clock.start()
        self.addCleanup(clock.stop)
        patch = mock.patch.object(config, "DB_PATH", ":memory:")
        patch.start()
        self.addCleanup(patch.stop)
        self.con = db.connect(config.DB_PATH)
        self.addCleanup(self.con.close)
        self.months = {UC: [month([reading(6), reading(7, hours=21)])]}
        self.client = mock.Mock(spec=api.Copel)
        self.client.all_ucs.return_value = [UC]
        self.client.anos.return_value = [2026]
        self.client.consumo_ano.side_effect = lambda uc, year: self.months[uc]
        self.client.consumo_diario.return_value = []
        self.client.consumo_diario_ref.return_value = []
        self.client.consumo_hora_smart.return_value = [
            {"hora": f"{hour:02d}:00:00", "consumo": 0} for hour in range(24)
        ]

    def sync(self):
        return db.sync(self.client, self.con, as_of=TODAY)

    def days(self, uc=UC):
        return self.con.execute(
            "SELECT data, consumo_kwh FROM consumo_dia WHERE uc=? ORDER BY data",
            (uc,)).fetchall()

    def test_imports_complete_daily_and_partial_hourly_readings(self):
        result = self.sync()
        self.assertEqual(result, ([UC], (1, 0), (1, 0, 1), 2))
        self.assertEqual(self.days(), [("2026-10-06", 24)])
        hours = self.con.execute(
            "SELECT data, COUNT(*), MAX(hora), MIN(source) FROM consumo_hora "
            "GROUP BY data ORDER BY data").fetchall()
        self.assertEqual(hours, [
            ("2026-10-06", 24, "23:00:00", "grafico"),
            ("2026-10-07", 21, "20:00:00", "grafico"),
        ])
        payload = report.report_uc(self.con, UC, as_of=TODAY)
        self.assertTrue(all(p["kwh"] is None for p in payload["hourlySeries"][-3:]))
        self.assertFalse(any("somatório horário" in note for note in payload["coverage"]))

    def test_partial_day_is_refreshed_and_imported_when_complete(self):
        self.sync()
        self.months[UC][0]["consumoDia"][1] = reading(7, value=2)
        result = self.sync()
        self.assertEqual(result, ([UC], (0, 1), (1, 0, 2), 0))
        self.assertEqual(self.days(), [("2026-10-06", 24), ("2026-10-07", 48)])
        self.assertEqual(self.con.execute(
            "SELECT COUNT(*), SUM(consumo_kwh) FROM consumo_hora "
            "WHERE data='2026-10-07'").fetchone(), (24, 48))

    def test_unchanged_cached_payload_still_imports_readings(self):
        m = self.months[UC][0]
        self.con.execute(
            "INSERT INTO consumo (uc,mes_referencia,ano,mes,raw_json) VALUES (?,?,?,?,?)",
            (UC, "10/2026", 2026, 10, json.dumps(m, ensure_ascii=False)))
        self.assertEqual(self.sync()[1], (0, 0))
        self.assertEqual(self.days(), [("2026-10-06", 24)])
        self.assertEqual(self.sync(), ([UC], (0, 0), (0, 0, 1), 0))

    def test_fresh_data_wins_without_losing_legacy_history(self):
        self.client.consumo_diario.return_value = [
            {"data": "05/10/2026", "consumo": 12},
            {"data": "06/10/2026", "consumo": 9},
        ]
        self.client.consumo_diario_ref.side_effect = (
            lambda uc, m, y: [{"data": "30/09/2026", "consumo": 10}]
            if m == 9 else [])
        self.sync()
        expected = [("2026-09-30", 10), ("2026-10-05", 12), ("2026-10-06", 24)]
        self.assertEqual(self.days(), expected)
        self.assertEqual(self.sync()[2], (0, 0, 3))
        self.assertEqual(self.days(), expected)

    def test_empty_nested_feed_keeps_legacy_hourly_data(self):
        self.months[UC] = [month()]
        self.client.consumo_hora_smart.return_value = [
            {"hora": f"{hour:02d}:00:00", "consumo": 1} for hour in range(24)
        ]
        with mock.patch.object(db, "HOURLY_LOOKBACK_DAYS", 1):
            self.assertEqual(self.sync()[3], 1)
        self.assertEqual(self.con.execute(
            "SELECT COUNT(*), MIN(source) FROM consumo_hora").fetchone(), (24, "smart"))

    def test_zeros_are_readings_not_padding_in_both_pages(self):
        self.months[UC] = [month([reading(6, value=0)])]
        self.sync()
        self.assertEqual(self.days(), [("2026-10-06", 0)])
        payload = report.report_uc(self.con, UC, as_of=TODAY)
        self.assertEqual(payload["hourlyProfile"], [0] * 24)
        self.assertEqual([p["kwh"] for p in payload["hourlySeries"]], [0] * 24)
        _, hours, _ = bill._period_series(self.con, UC, "2026-10-06", "2026-10-06")
        self.assertFalse(hours[0]["incomplete"])
        self.assertEqual([p["kwh"] for p in hours[0]["points"]], [0] * 24)

    def test_replaces_legacy_padding_with_a_partial_snapshot(self):
        self.con.executemany(
            "INSERT INTO consumo_hora (uc,data,hora,consumo_kwh) VALUES (?,?,?,?)",
            [(UC, "2026-10-07", f"{h:02d}:00:00", 0) for h in range(24)])
        self.sync()
        self.assertEqual(self.con.execute(
            "SELECT COUNT(*), MAX(hora) FROM consumo_hora "
            "WHERE data='2026-10-07'").fetchone(), (21, "20:00:00"))

    def test_keeps_units_separate(self):
        self.client.all_ucs.return_value = [UC, OTHER]
        self.months[OTHER] = [month([reading(6, value=2)])]
        self.sync()
        self.assertEqual(self.days(UC), [("2026-10-06", 24)])
        self.assertEqual(self.days(OTHER), [("2026-10-06", 48)])
        self.assertEqual(self.con.execute(
            "SELECT SUM(consumo_kwh) FROM consumo_hora WHERE uc=?", (OTHER,)
        ).fetchone()[0], 48)

    def test_open_cycle_is_not_shown_as_a_finished_invoice(self):
        self.months[UC].insert(0, month(
            start="25/08/2026", end="23/09/2026", reference="09/2026"))
        self.sync()
        payload = report.report_uc(self.con, UC, as_of=TODAY)
        self.assertEqual([m["label"] for m in payload["monthly"]], ["09/2026"])
        bills = bill.bill_uc(self.con, UC, as_of=TODAY)
        self.assertEqual([b["reference"] for b in bills["bills"]], ["09/2026"])
        self.assertIsNotNone(bills["current"])

    def test_resolves_calendar_dates_across_month_and_year_boundaries(self):
        cases = [
            (month([reading(30), reading(6)], end="23/10/2026"),
             ["2026-09-30", "2026-10-06"]),
            (month([reading(31), reading(6)], start="24/12/2025",
                   end="23/01/2026", reference="01/2026"),
             ["2025-12-31", "2026-01-06"]),
            (month([reading(29), reading(1)], start="24/02/2024",
                   end="23/03/2024", reference="03/2024"),
             ["2024-02-29", "2024-03-01"]),
            (month([reading(23), reading(24), reading(25, hours=11)],
                   start="24/10/2026", end="24/11/2026", reference="11/2026"),
             ["2026-11-23", "2026-11-24", "2026-11-25"]),
            (month([reading(24), reading(25), reading(1), reading(24)],
                   start="24/10/2026", end="24/11/2026", reference="11/2026"),
             ["2026-10-24", "2026-10-25", "2026-11-01", "2026-11-24"]),
        ]
        for m, expected in cases:
            with self.subTest(reference=m["mesReferencia"]):
                self.assertEqual([r[0] for r in api.daily_readings(m)], expected)

    def test_rejects_ambiguous_or_out_of_period_dates(self):
        cases = [
            ([reading(24)], "24/11/2026"),
            ([reading(32)], "24/11/2026"),
            ([reading(20), reading(19)], "24/11/2026"),
            ([reading(24), reading(25)], "25/11/2026"),
        ]
        for days, end in cases:
            with self.subTest(days=[d["dataRegistro"] for d in days], end=end), \
                    self.assertRaisesRegex(CopelError, "não é única no ciclo"):
                list(api.daily_readings(
                    month(days, start="24/10/2026", end=end, reference="11/2026")))

    def test_hour_command_prefers_fresh_feed_and_reports_partial_data(self):
        client = api.Copel("00000000000", "senha")
        with mock.patch.object(client, "anos", return_value=[2026]), mock.patch.object(
                client, "consumo_ano", return_value=self.months[UC]), mock.patch.object(
                client, "consumo_hora_smart") as legacy:
            rows = client.consumo_hora(UC, 7, 10, 2026)
        self.assertEqual(len(rows), 21)
        legacy.assert_not_called()
        self.client.consumo_hora.return_value = rows
        self.client.all_ucs.return_value = [UC]
        output = io.StringIO()
        connection = mock.Mock(wraps=self.con)
        connection.close = mock.Mock()
        with mock.patch("copel.cli.connect", return_value=connection), \
                mock.patch("sys.argv", ["copel", "hora", "7/10/2026"]), \
                contextlib.redirect_stdout(output):
            cli.cmd_hora(self.client)
        self.assertIn("leitura parcial", output.getvalue())
        self.assertIn("salvo em", output.getvalue())
        self.assertEqual(self.con.execute(
            "SELECT COUNT(*), MIN(source) FROM consumo_hora").fetchone(), (21, "grafico"))

    def test_hour_command_falls_back_for_dates_missing_from_fresh_feed(self):
        client = api.Copel("00000000000", "senha")
        legacy_rows = [{"hora": "00:00:00", "consumo": 1}]
        with mock.patch.object(client, "anos", return_value=[2026]), mock.patch.object(
                client, "consumo_ano", return_value=self.months[UC]), mock.patch.object(
                client, "consumo_hora_smart", return_value=legacy_rows):
            self.assertEqual(client.consumo_hora(UC, 5, 10, 2026), legacy_rows)

    def test_hour_command_keeps_cached_fresh_data_when_only_legacy_is_available(self):
        self.sync()
        self.client.consumo_hora.return_value = [
            {"hora": f"{h:02d}:00:00", "consumo": 0.1} for h in range(24)]
        connection = mock.Mock(wraps=self.con)
        connection.close = mock.Mock()
        output = io.StringIO()
        with mock.patch("copel.cli.connect", return_value=connection), \
                mock.patch("sys.argv", ["copel", "hora", "6/10/2026"]), \
                contextlib.redirect_stdout(output):
            cli.cmd_hora(self.client)
        self.assertIn("total 24.00 kWh", output.getvalue())
        self.assertEqual(self.con.execute(
            "SELECT SUM(consumo_kwh), MIN(source) FROM consumo_hora "
            "WHERE data='2026-10-06'").fetchone(), (24, "grafico"))

    def test_hour_command_finds_december_readings_in_next_years_cycle(self):
        client = api.Copel("00000000000", "senha")
        months = [month([reading(31)], start="24/12/2025", end="23/01/2026",
                        reference="01/2026")]
        with mock.patch.object(client, "anos", return_value=[2025, 2026]), mock.patch.object(
                client, "consumo_ano", side_effect=lambda uc, y: months if y == 2026 else []):
            self.assertEqual(len(client.consumo_hora(UC, 31, 12, 2025)), 24)

    def test_old_database_migrates_without_losing_hourly_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.db")
            with sqlite3.connect(path) as con:
                con.execute(
                    "CREATE TABLE consumo_hora (uc TEXT, data TEXT, hora TEXT, "
                    "consumo_kwh REAL, updated_at TEXT, PRIMARY KEY (uc,data,hora))")
                con.execute("INSERT INTO consumo_hora VALUES (?,?,?,?,?)",
                            (UC, "2026-10-05", "23:00:00", 1, "original"))
            with mock.patch.object(config, "DB_PATH", path):
                for _ in range(2):
                    con = db.connect(config.DB_PATH)
                    try:
                        self.assertEqual(con.execute(
                            "SELECT consumo_kwh,source,updated_at FROM consumo_hora"
                        ).fetchall(), [(1, "smart", "original")])
                    finally:
                        con.close()


if __name__ == "__main__":
    unittest.main()
