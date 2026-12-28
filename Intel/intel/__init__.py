"""The Celery app is loaded lazily: importing ``intel.contracts`` in another service must not register intel schedules
there.
"""
from intel._version import version as __version__


def __getattr__(name: str):
    if name == 'app':
        from intel.runtime import app  # pylint: disable=import-outside-toplevel
        return app
    raise AttributeError(f"module 'intel' has no attribute {name!r}")
