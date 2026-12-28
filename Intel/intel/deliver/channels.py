from __future__ import annotations

import logging

from pymongo.database import Database

from intel.deliver.breaking_mail import EmailSender
from intel.deliver.discord import DiscordConfig, DiscordSender
from intel.llm.base import LLMClient
from intel.process.breaking import Sender

log = logging.getLogger(__name__)


def breaking_senders(db: Database, client: LLMClient) -> list[Sender]:
    try:
        config = DiscordConfig.from_env()
    except ValueError as exc:
        log.error('breaking alerts go by email only: %s', exc)
        config = None
    return [EmailSender(db, client), *([DiscordSender(config)] if config and 'breaking' in config.channels else [])]
