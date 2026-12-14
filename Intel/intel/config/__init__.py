"""Settings = defaults (``defaults.py``) deep-merged with the one ``intel_setting`` document."""
from __future__ import annotations

from pydantic import ValidationError
from pymongo.database import Database

from intel.config.defaults import DEFAULTS, KNOWN_MODELS, PURPOSES, IntelSettings
from intel.store import SETTINGS_COLLECTION

_DOC_ID = 'global'


def _merge(base: dict, overrides: dict) -> dict:
    out = dict(base)
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


class InvalidOverrides(ValueError):
    """The stored overrides no longer validate (e.g. a field a later release renamed)."""


def _apply(overrides: dict) -> IntelSettings:
    try:
        return IntelSettings.model_validate(_merge(DEFAULTS.model_dump(), overrides))
    except ValidationError as exc:
        raise InvalidOverrides(f'invalid intel settings override: {exc}') from exc


def stored_overrides(db: Database) -> dict | None:
    doc = db[SETTINGS_COLLECTION].find_one({'_id': _DOC_ID})
    return doc['overrides'] if doc else None


def load_settings(db: Database) -> IntelSettings:
    """Defaults deep-merged with the stored overrides; ``InvalidOverrides`` if they do not validate."""
    overrides = stored_overrides(db)
    return DEFAULTS if overrides is None else _apply(overrides)


def save_overrides(db: Database, overrides: dict) -> IntelSettings:
    """Validate, then store ``overrides`` (replacing earlier ones). Returns the new settings."""
    settings = _apply(overrides)
    db[SETTINGS_COLLECTION].replace_one({'_id': _DOC_ID}, {'_id': _DOC_ID, 'overrides': overrides},
                                        upsert=True)
    return settings


__all__ = ['DEFAULTS', 'KNOWN_MODELS', 'PURPOSES', 'IntelSettings', 'InvalidOverrides',
           'load_settings', 'save_overrides', 'stored_overrides']
