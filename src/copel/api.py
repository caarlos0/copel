"""HTTP client for Copel's private mobile API."""

import datetime
import json
import os
import secrets
import urllib.error
import urllib.request

from .config import BASE_API, BASE_AUTH, BASE_WWW, BASIC, X_API_KEY
from .errors import CopelAPIError, CopelAuthError, CopelError
from .fmt import iso_date, to_date


def _resolve_dates(numbers, start, end):
    by_day = {}
    for offset in range((end - start).days + 1):
        date = start + datetime.timedelta(days=offset)
        by_day.setdefault(date.day, []).append(date)
    dp = {date: [(date,)] for date in by_day.get(numbers[0], ())}
    for number in numbers[1:]:
        nxt = {}
        for date in by_day.get(number, ()):
            paths = [
                path + (date,)
                for prev, prev_paths in dp.items()
                if prev < date
                for path in prev_paths
            ][:2]
            if paths:
                nxt[date] = paths
        dp = nxt
    return [path for paths in dp.values() for path in paths]


def daily_readings(month, as_of=None):
    """Resolve day-only records against the actual billing period."""
    days = month.get("consumoDia") or []
    if not days:
        return
    start = to_date(iso_date(month["dataInicioFaturamento"]))
    closed = bool(month.get("dataFimFaturamento"))
    end = (to_date(iso_date(month["dataFimFaturamento"]))
           if closed else as_of or datetime.date.today())
    numbers = [int(day["dataRegistro"]) for day in days]
    solutions = _resolve_dates(numbers, start, end)
    # Closed cycles can include a trailing partial reading on the day after
    # dataFimFaturamento before the next cycle starts.
    if not solutions and closed:
        solutions = _resolve_dates(numbers, start, end + datetime.timedelta(days=1))
    if len(solutions) != 1:
        dias = ", ".join(f"{n:02d}" for n in numbers)
        raise CopelError(
            f"data da leitura {dias} não é única no ciclo "
            f"{month['mesReferencia']} ({start:%d/%m/%Y}–{end:%d/%m/%Y})")
    for date, day in zip(solutions[0], days):
        hours = [
            {"hora": datetime.time.fromisoformat(h["horaRegistro"]).isoformat(),
             "consumo": h["consumo"], "source": "grafico"}
            for h in day.get("consumoHora") or []
        ]
        yield date.isoformat(), day["consumoTotalDia"], hours


def load_state(path):
    """Persisted device pair. An unreadable or truncated file is treated as
    absent, so a bad write cannot leave every command failing on startup."""
    if not path:
        return {}
    try:
        with open(path) as f:
            state = json.load(f)
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def save_state(path, state):
    if not path:
        return
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, path)


class Copel:
    """A client for one Copel account.

    `state_path` is where the registered device pair is kept between runs; with
    None it lives in memory only, and a new device is registered per instance
    unless `device_id` and `copel_id` are given. `uc` restricts `all_ucs` to a
    single consumer unit."""

    def __init__(self, cpf, password, *, state_path=None, device_id=None,
                 copel_id=None, uc=None):
        self._cpf = cpf
        self._password = password
        self._state_path = state_path
        self._chave = None
        self._device_id = device_id
        self._copel_id = copel_id
        self._uc = uc

    def _headers(self, chave=None):
        h = {
            "authorization": BASIC,
            "x-api-key": X_API_KEY,
            "accept": "application/json",
            "content-type": "application/json; charset=utf-8",
            "accept-encoding": "identity",
            "user-agent": "Dart/3.13 (dart:io)",
            "origem": "MBF",
            "info-app-versao": "4.7.0",
            "info-so": "ios",
        }
        if chave:
            h["chave-acesso"] = chave
        return h

    def _call(self, method, url, body=None, chave=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, headers=self._headers(chave), method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")

    def _json(self, method, url, body=None, chave=None):
        """Call and decode JSON, failing loudly on a non-2xx status. Without
        this every caller would read an error body as empty data and a failed
        sync would look like a successful one."""
        status, body = self._call(method, url, body, chave)
        if not 200 <= status < 300:
            raise CopelAPIError(f"{method} {url} falhou ({status}): {body[:200]}",
                                status, body[:200])
        try:
            return json.loads(body)
        except ValueError:
            raise CopelAPIError(f"{method} {url} resposta inválida ({status}): {body[:200]}",
                                status, body[:200]) from None

    def _register(self, device_id):
        """Register a device and return its copelId. A synthetic (random)
        deviceId registers fine without a push token; the returned copelId is
        paired with it and used to authenticate the account."""
        data = self._json(
            "POST",
            f"{BASE_WWW}/app/v3/dispositivo/registrar",
            {"deviceId": device_id, "so": "I", "notificacao": False, "token": ""},
        )
        if not data.get("copelId"):
            body = json.dumps(data)[:200]
            raise CopelAPIError(f"registro do dispositivo falhou: {body}", body=body)
        return data["copelId"]

    @property
    def device_id(self):
        """A device id registered to Copel. The one given, else the persisted
        synthetic one, else a freshly generated one (registered on first use)."""
        if not self._device_id:
            self._device_id = (load_state(self._state_path).get("device_id")
                               or secrets.token_hex(32))
        return self._device_id

    @property
    def copel_id(self):
        """Account id paired with device_id. Reuses the persisted pair and
        registers only when there is none for this device; a login needs the
        copelId that device_id was registered with."""
        if not self._copel_id:
            state = load_state(self._state_path)
            if state.get("device_id") == self.device_id:
                self._copel_id = state.get("copel_id")
        if not self._copel_id:
            self._copel_id = self._register(self.device_id)
            save_state(self._state_path,
                       {"device_id": self.device_id, "copel_id": self._copel_id})
        return self._copel_id

    def login(self):
        """Mint a fresh chave-acesso from CPF + password."""
        if not (self._cpf and self._password):
            raise CopelAuthError("CPF and password are required")
        status, body = self._call(
            "POST",
            f"{BASE_AUTH}/auth/authorize",
            {"documento": self._cpf, "copelId": self.copel_id, "deviceId": self.device_id,
             "senha": self._password},
        )
        message = f"login failed ({status}): {body[:200]}"
        if status in (401, 403):
            raise CopelAuthError(message, status, body[:200])
        if status != 200:
            raise CopelAPIError(message, status, body[:200])
        try:
            data = json.loads(body)
        except ValueError:
            raise CopelAPIError(message, status, body[:200]) from None
        if not data.get("chaveAcesso"):
            raise CopelAuthError(message, status, body[:200])
        self._chave = data["chaveAcesso"]
        return data

    @property
    def chave(self):
        if not self._chave:
            self.login()
        return self._chave

    def ucs(self):
        return self._json("GET", f"{BASE_WWW}/uc/v3/listar", chave=self.chave).get("listaUcs", [])

    def all_ucs(self):
        """The UC given to the constructor, else every UC on the account."""
        return [self._uc] if self._uc else [u["numUC"] for u in self.ucs()]

    def anos(self, uc):
        return self._json("GET", f"{BASE_API}/grafico-consumo/anos-filtro?uc={uc}", chave=self.chave)

    def consumo_ano(self, uc, ano):
        """Monthly consumption, including recent nested daily/hourly readings.

        `anos-filtro` can list a year this UC has no invoice in, which answers
        444 RGC03 "Sem dados de faturamento para o período informado." That is
        an empty year, not a failure, so it comes back as an empty list."""
        try:
            data = self._json(
                "GET",
                f"{BASE_API}/grafico-consumo/uc/{uc}?anoReferencia={ano}",
                chave=self.chave,
            )
        except CopelAPIError as e:
            if e.status == 444 and '"RGC03"' in (e.body or ""):
                return []
            raise
        return data.get("dadosConsumo", [])

    def consumo_diario(self, uc):
        """Per-day kWh for the current billing cycle. Returns a list of
        {"data": "DD/MM/YYYY", "consumo": kWh}."""
        return self._json(
            "GET",
            f"{BASE_WWW}/v2/smart/consumo/mensal/{uc}/atual/listar",
            chave=self.chave,
        ).get("consumos", [])

    def consumo_diario_ref(self, uc, mes, ano):
        """Per-day kWh for one past billing cycle, same shape as
        `consumo_diario`. The month is non-zero-padded and the year is the last
        two digits, e.g. 9/26 for the cycle billed as 09/2026.

        Copel keeps roughly the last 7 cycles here; older ones answer 444
        "Período informado não permitido.", which comes back as an empty list."""
        status, body = self._call(
            "GET",
            f"{BASE_WWW}/v2/smart/consumo/mensal/{uc}/mesAnoRef/{int(mes)}/{int(ano) % 100}/listar",
            chave=self.chave,
        )
        if status != 200:
            return []
        try:
            return json.loads(body).get("consumos") or []
        except ValueError:
            return []

    def consumo_hora(self, uc, day, month, year):
        """Prefer the fresh nested readings, falling back to the smart feed."""
        date = datetime.date(int(year), int(month), int(day))
        for ano in self.anos(uc):
            if int(ano) != date.year and not (date.month == 12 and int(ano) == date.year + 1):
                continue
            for m in self.consumo_ano(uc, ano):
                for iso, _, hours in daily_readings(m):
                    if iso == date.isoformat() and hours:
                        return hours
        return self.consumo_hora_smart(uc, day, month, year)

    def consumo_hora_smart(self, uc, day, month, year):
        """Per-hour kWh for one day: [{"hora": "HH:00:00", "consumo": kWh}].
        Date parts are non-zero-padded. Note: many meters report daily totals
        only, so every hour may come back as 0."""
        return self._json(
            "GET",
            f"{BASE_WWW}/v2/smart/consumo/diario/{uc}/data/{int(day)}/{int(month)}/{int(year)}/listar",
            chave=self.chave,
        ).get("consumos", [])

    def consumo_history(self, uc):
        rows = []
        for ano in self.anos(uc):
            rows.extend(self.consumo_ano(uc, ano))
        rows.sort(key=lambda m: m["mesReferencia"].split("/")[::-1])
        return rows

    def faturas(self):
        return self._json("GET", f"{BASE_WWW}/fatura/v3/documento/{self._cpf}/listar", chave=self.chave)
