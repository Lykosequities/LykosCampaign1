"""Outside connections, built from settings. Tests swap these for fakes."""
from dataclasses import dataclass
from typing import Callable

from sqlalchemy.orm import Session

from . import config
from .apollo import Apollo
from .attio import AttioClient
from .gmail import Gmail
from .granola import Granola
from .llm import LLM
from .models import Setting


def _gmail(s: Session):
    row = s.get(Setting, "google_refresh_token")
    return Gmail(row.value) if row and row.value and config.google_client_id() else None


@dataclass
class Services:
    attio: Callable = lambda: AttioClient(config.attio_api_key()) if config.attio_api_key() else None
    gmail: Callable = _gmail
    granola: Callable = lambda: Granola(config.granola_api_key()) if config.granola_api_key() else None
    llm: Callable = lambda: (LLM(config.anthropic_api_key(), config.anthropic_model())
                             if config.anthropic_api_key() else None)
    apollo: Callable = lambda: Apollo(config.apollo_api_key()) if config.apollo_api_key() else None
    background: bool = True  # False runs long jobs inline (tests)
