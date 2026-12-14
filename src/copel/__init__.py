"""Unofficial client for Copel's mobile API.

    client = Copel(cpf, password, state_path=".copel_state.json")
    summary = sync(client, "copel.db")
"""

from .api import Copel
from .db import SyncSummary
from .db import sync_path as sync
from .errors import CopelAPIError, CopelAuthError, CopelError

__all__ = ["Copel", "CopelAPIError", "CopelAuthError", "CopelError", "SyncSummary", "sync"]
