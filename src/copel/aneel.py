"""ANEEL tariff-flag history from the official open-data CSV."""

import csv
import io
import os
import urllib.request

FLAGS_URL = (
    "https://dadosabertos.aneel.gov.br/dataset/"
    "7f43a020-6dc5-44b8-80b4-d97eaa94436c/resource/"
    "0591b8f6-fe54-437b-b72b-1aa2efd46e42/download/"
    "bandeira-tarifaria-acionamento.csv"
)


def parse_flags(text):
    """Map YYYY-MM to the national flag and its surcharge in R$/MWh."""
    rows = csv.DictReader(io.StringIO(text), delimiter=";")
    required = {"DatCompetencia", "NomBandeiraAcionada", "VlrAdicionalBandeira"}
    if not rows.fieldnames or not required.issubset(rows.fieldnames):
        raise ValueError("CSV de bandeiras da ANEEL mudou de formato")

    flags = {}
    for row in rows:
        raw = row["VlrAdicionalBandeira"].strip() or "0"
        additional = float(raw.replace(".", "").replace(",", "."))
        flags[row["DatCompetencia"][:7]] = {
            "name": row["NomBandeiraAcionada"].strip(),
            "additional": round(additional, 2),
        }
    return flags


def load_flags(cache_path):
    """Fetch the latest flags, falling back explicitly to the local cache."""
    request = urllib.request.Request(
        FLAGS_URL,
        headers={"accept": "text/csv", "user-agent": "copel/0.1"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read().decode("utf-8-sig")
        flags = parse_flags(text)
    except (OSError, ValueError) as error:
        try:
            with open(cache_path, encoding="utf-8") as cache:
                flags = parse_flags(cache.read())
        except (OSError, ValueError):
            return {}, f"não foi possível carregar as bandeiras da ANEEL: {error}"
        return flags, f"não foi possível atualizar as bandeiras da ANEEL; usando {cache_path}"

    try:
        with open(cache_path + ".tmp", "w", encoding="utf-8") as cache:
            cache.write(text)
        os.replace(cache_path + ".tmp", cache_path)
    except OSError as error:
        return flags, f"bandeiras carregadas, mas o cache não pôde ser salvo: {error}"
    return flags, None
