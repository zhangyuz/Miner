"""Market intel: sources -> items -> stories -> themes -> metrics -> calls.

Layers talk only through Mongo documents shaped by ``intel.contracts``.
``intel.app`` (the Celery app, for ``celery --app=intel``) is loaded lazily: importing any other
intel module never wires Celery signals or schedules.
"""
from ._version import version as __version__


def __getattr__(name: str):
    if name == 'app':
        from intel.runtime import app  # pylint: disable=import-outside-toplevel
        return app
    raise AttributeError(f"module 'intel' has no attribute {name!r}")
