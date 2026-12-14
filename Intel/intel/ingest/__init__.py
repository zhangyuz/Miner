"""Collectors: one adapter per external source; each returns a RoundResult.

twscrape (``x``) posts usage events to PostHog unless ``TWS_TELEMETRY=0``. The package sets it
here, before any collector module can import twscrape, unless the environment already chose
(the compose file sets it too; this covers dev and spike runs outside the container).
"""
import os

os.environ.setdefault('TWS_TELEMETRY', '0')
