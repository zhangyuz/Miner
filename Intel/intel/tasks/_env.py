"""Container paths from the environment: the compose file points them at the intel volumes, so a
redeploy keeps the embedding model, the GDELT cache and the X account pool. Unset or blank, the
config values stay (tests and dev use their own temp dirs). ``EMBED_CACHE_ENV`` sets
``embed.cache_dir`` (fastembed model files), ``GDELT_CACHE_ENV`` ``gdelt_client.cache_dir`` and
``X_POOL_DB_ENV`` ``x.pool_db`` (``intel.ingest.x`` reads it as well).
"""
from __future__ import annotations

import os
from collections.abc import Mapping

from intel.config import IntelSettings

EMBED_CACHE_ENV = 'INTEL_EMBED_CACHE_DIR'
GDELT_CACHE_ENV = 'INTEL_GDELT_CACHE_DIR'
X_POOL_DB_ENV = 'INTEL_X_POOL_DB'

_SECTION_AND_FIELD_BY_ENV = {
    EMBED_CACHE_ENV: ('embed', 'cache_dir'),
    GDELT_CACHE_ENV: ('gdelt_client', 'cache_dir'),
    X_POOL_DB_ENV: ('x', 'pool_db'),
}


def with_env_paths(settings: IntelSettings,
                   environ: Mapping[str, str] | None = None) -> IntelSettings:
    """``settings`` with every path whose env variable is set replaced; the same object if none is."""
    environ = os.environ if environ is None else environ
    sections: dict[str, dict[str, str]] = {}
    for env, (section, name) in _SECTION_AND_FIELD_BY_ENV.items():
        value = (environ.get(env) or '').strip()
        if value:
            sections.setdefault(section, {})[name] = value
    if not sections:
        return settings
    return settings.model_copy(update={
        section: getattr(settings, section).model_copy(update=fields)
        for section, fields in sections.items()})
