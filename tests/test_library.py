"""The library surface: no .env/environment reads, in-memory state, typed
errors, and the CLI turning those errors into a failing exit. No network."""

import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

import copel
from copel import api, cli
from copel.errors import CopelAPIError, CopelAuthError, CopelError

AUTH = f"{api.BASE_AUTH}/auth/authorize"
REGISTER = f"{api.BASE_WWW}/app/v3/dispositivo/registrar"


def responder(routes):
    """A stand-in for Copel._call: answers by URL and records every call."""
    calls = []

    def call(method, url, body=None, chave=None):
        calls.append((method, url, body))
        return routes[url]
    return call, calls


class InTempDir(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        cwd = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, cwd)


class ConstructorTest(InTempDir):
    def test_ignores_dotenv_and_environment(self):
        with open(".env", "w") as f:
            f.write("COPEL_CPF=env-cpf\nCOPEL_PASSWORD=env-pass\nDEVICE_ID=env-device\n"
                    "COPEL_ID=env-copel\nUC=env-uc\n")
        env = {"COPEL_CPF": "os-cpf", "COPEL_PASSWORD": "os-pass", "DEVICE_ID": "os-device",
               "COPEL_ID": "os-copel", "UC": "os-uc"}
        call, calls = responder({REGISTER: (200, json.dumps({"copelId": "new-copel"})),
                                 AUTH: (200, json.dumps({"chaveAcesso": "k"}))})
        with mock.patch.dict(os.environ, env), \
                mock.patch("builtins.open", side_effect=AssertionError("file opened")):
            c = copel.Copel("123", "pw")
            with mock.patch.object(c, "_call", call):
                c.login()
        self.assertEqual(len(c.device_id), 64)
        self.assertNotIn(c.device_id, ("env-device", "os-device"))
        self.assertIsNone(c._uc)
        self.assertEqual(calls, [
            ("POST", REGISTER, {"deviceId": c.device_id, "so": "I", "notificacao": False,
                                "token": ""}),
            ("POST", AUTH, {"documento": "123", "copelId": "new-copel",
                            "deviceId": c.device_id, "senha": "pw"}),
        ])

    def test_explicit_values_are_used(self):
        c = copel.Copel("123", "pw", device_id="d" * 64, copel_id="cid", uc="42")
        self.assertEqual((c.device_id, c.copel_id, c.all_ucs()), ("d" * 64, "cid", ["42"]))


class StateTest(InTempDir):
    def routes(self):
        return {REGISTER: (200, json.dumps({"copelId": "cid"})),
                AUTH: (200, json.dumps({"chaveAcesso": "k"}))}

    def test_no_state_path_writes_nothing(self):
        c = copel.Copel("123", "pw")
        call, calls = responder(self.routes())
        with mock.patch.object(c, "_call", call):
            c.login()
            c.login()
        self.assertEqual(c.chave, "k")
        self.assertEqual([url for _, url, _ in calls], [REGISTER, AUTH, AUTH])
        self.assertEqual(os.listdir(self.dir), [])

    def test_state_path_persists_and_reuses_the_device_pair(self):
        path = os.path.join(self.dir, "state.json")
        first = copel.Copel("123", "pw", state_path=path)
        call, calls = responder(self.routes())
        with mock.patch.object(first, "_call", call):
            first.login()
        with open(path) as f:
            self.assertEqual(json.load(f), {"device_id": first.device_id, "copel_id": "cid"})
        second = copel.Copel("123", "pw", state_path=path)
        call, calls = responder(self.routes())
        with mock.patch.object(second, "_call", call):
            second.login()
        self.assertEqual(second.device_id, first.device_id)
        self.assertEqual([url for _, url, _ in calls], [AUTH])


class ErrorTest(unittest.TestCase):
    def client(self, routes):
        c = copel.Copel("123", "pw", device_id="d" * 64, copel_id="cid")
        call, _ = responder(routes)
        patch = mock.patch.object(c, "_call", call)
        patch.start()
        self.addCleanup(patch.stop)
        return c

    def test_login_refused_raises_auth_error(self):
        for status in (401, 403):
            with self.subTest(status=status):
                c = self.client({AUTH: (status, '{"mensagem":"Senha inválida"}')})
                with self.assertRaises(CopelAuthError) as ctx:
                    c.login()
                self.assertEqual(ctx.exception.status, status)
                self.assertIn("Senha inválida", ctx.exception.body)
                self.assertIsInstance(ctx.exception, CopelError)

    def test_login_without_credentials_raises_auth_error(self):
        with self.assertRaises(CopelAuthError):
            copel.Copel(None, None, device_id="d" * 64, copel_id="cid").login()

    def test_server_error_raises_api_error(self):
        c = self.client({AUTH: (200, json.dumps({"chaveAcesso": "k"})),
                         f"{api.BASE_WWW}/uc/v3/listar": (500, "<html>boom</html>")})
        with self.assertRaises(CopelAPIError) as ctx:
            c.ucs()
        self.assertEqual(ctx.exception.status, 500)
        self.assertEqual(ctx.exception.body, "<html>boom</html>")
        self.assertIn("falhou (500)", str(ctx.exception))

    def test_year_without_billing_data_is_empty_not_an_error(self):
        url = f"{api.BASE_API}/grafico-consumo/uc/111?anoReferencia="
        c = self.client({
            AUTH: (200, json.dumps({"chaveAcesso": "k"})),
            url + "2025": (444, '{"codigo":"RGC03","mensagem":"Sem dados de faturamento '
                                'para o período informado"}'),
            url + "2024": (444, '{"codigo":"XYZ","mensagem":"outro erro"}'),
        })
        self.assertEqual(c.consumo_ano("111", 2025), [])
        with self.assertRaises(CopelAPIError):
            c.consumo_ano("111", 2024)

    def test_login_server_error_with_html_body_raises_api_error(self):
        c = self.client({AUTH: (500, "<html>boom</html>")})
        with self.assertRaises(CopelAPIError) as ctx:
            c.login()
        self.assertEqual(ctx.exception.status, 500)


class SyncTest(InTempDir):
    def test_sync_writes_the_given_path_and_summarises(self):
        client = mock.Mock(spec=api.Copel)
        client.all_ucs.return_value = ["111"]
        client.anos.return_value = [2026]
        client.consumo_ano.return_value = [{
            "mesReferencia": "09/2026", "consumoTotalMes": 300, "valorFatura": "R$ 250,00",
            "dataInicioFaturamento": "24/08/2026", "dataFimFaturamento": "23/09/2026",
            "consumoDia": []}]
        client.consumo_diario.return_value = [{"data": "01/10/2026", "consumo": 9.5}]
        client.consumo_diario_ref.return_value = []
        client.consumo_hora_smart.return_value = []
        path = os.path.join(self.dir, "data", "x.db")
        os.mkdir(os.path.dirname(path))
        summary = copel.sync(client, path)
        self.assertEqual(summary, copel.SyncSummary(
            ucs=["111"], monthly_inserted=1, monthly_updated=0, daily_inserted=1,
            daily_updated=0, daily_feed=1, hourly_days=0))
        with contextlib.closing(sqlite3.connect(path)) as con:
            self.assertEqual(con.execute("SELECT data, consumo_kwh FROM consumo_dia").fetchall(),
                             [("2026-10-01", 9.5)])
        self.assertEqual(copel.sync(client, path).monthly_inserted, 0)


class CliErrorTest(unittest.TestCase):
    def run_main(self, error, env):
        class Failing:
            _uc = None

            def all_ucs(self):
                raise error

        stderr = io.StringIO()
        with mock.patch.object(cli, "client", return_value=Failing()), \
                mock.patch.object(cli, "cfg", side_effect=env.get), \
                mock.patch.object(sys, "argv", ["copel", "consumo"]), \
                contextlib.redirect_stderr(stderr), \
                self.assertRaises(SystemExit) as ctx:
            cli.main()
        return ctx.exception.code

    def test_copel_error_becomes_a_failing_exit_with_its_message(self):
        creds = {"COPEL_CPF": "1", "COPEL_PASSWORD": "2"}
        code = self.run_main(CopelAPIError("GET x falhou (500): boom", 500, "boom"), creds)
        self.assertEqual(code, "GET x falhou (500): boom")  # printed; exit status 1
        code = self.run_main(CopelAuthError("login failed (401): no", 401, "no"), creds)
        self.assertEqual(code, "login failed (401): no")

    def test_missing_credentials_keep_the_dotenv_hint(self):
        code = self.run_main(CopelAuthError("CPF and password are required"), {})
        self.assertEqual(code, "Set COPEL_CPF and COPEL_PASSWORD in .env")


if __name__ == "__main__":
    unittest.main()
