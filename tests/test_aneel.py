"""Tests for ANEEL tariff-flag parsing and caching."""

import os
import tempfile
import unittest
from unittest import mock

from copel import aneel

CSV = """"DatGeracaoConjuntoDados";"DatCompetencia";"NomBandeiraAcionada";"VlrAdicionalBandeira"
"2026-10-01";"2026-08-01";"Amarela";"18,85"
"2026-10-01";"2026-09-01";"Verde";",00"
"""


class Response:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self):
        return CSV.encode()


class AneelTest(unittest.TestCase):
    def test_parses_flags_and_decimal_comma(self):
        self.assertEqual(aneel.parse_flags(CSV), {
            "2026-08": {"name": "Amarela", "additional": 18.85},
            "2026-09": {"name": "Verde", "additional": 0.0},
        })

    def test_fetches_and_caches_the_official_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "flags.csv")
            with mock.patch("urllib.request.urlopen", return_value=Response()):
                flags, warning = aneel.load_flags(path)
            self.assertIsNone(warning)
            self.assertEqual(flags["2026-08"]["name"], "Amarela")
            with open(path) as cache:
                self.assertEqual(cache.read(), CSV)

    def test_uses_the_cache_when_aneel_is_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "flags.csv")
            with open(path, "w") as cache:
                cache.write(CSV)
            with mock.patch("urllib.request.urlopen", side_effect=OSError("offline")):
                flags, warning = aneel.load_flags(path)
            self.assertEqual(flags["2026-09"]["name"], "Verde")
            self.assertIn("usando", warning)


if __name__ == "__main__":
    unittest.main()
