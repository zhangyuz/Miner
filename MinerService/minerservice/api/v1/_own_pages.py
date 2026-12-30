"""Guards of what only our own pages and scripts may use. A Cloudflare Tunnel is recognised by its headers only:
the real protection is Cloudflare Access with a check of its token (docs/TODO.md, cloudflare-tunnel).
"""
import os
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException
from fastapi.requests import HTTPConnection

ALLOWED_HOSTS_ENV = 'INTEL_ALLOWED_HOSTS'
DEFAULT_ALLOWED_HOSTS = frozenset({'localhost', '127.0.0.1', '::1', 'miner', 'minerservice', 'miner-service'})


def allowed_hosts() -> frozenset[str]:
    configured = {h.strip().lower() for h in os.environ.get(ALLOWED_HOSTS_ENV, '').split(',') if h.strip()}
    return frozenset(configured) or DEFAULT_ALLOWED_HOSTS


def host_name(host_header: str) -> str:
    """``[::1]:3080`` -> ``::1``, ``localhost:80`` -> ``localhost``"""
    host = host_header.strip().lower()
    if host.startswith('['):
        return host[1:host.index(']')] if ']' in host else host
    return host.rsplit(':', 1)[0] if host.count(':') == 1 else host


def exposure_tripwire(connection: HTTPConnection) -> None:
    if 'cf-connecting-ip' in connection.headers and 'cf-access-jwt-assertion' not in connection.headers:
        raise HTTPException(status_code=403, detail='private: use Cloudflare Access')


def trusted_host(connection: HTTPConnection) -> None:
    """A page whose own name resolves to 127.0.0.1 would otherwise count as ours (DNS rebinding)."""
    if host_name(connection.headers.get('host', '')) not in allowed_hosts():
        raise HTTPException(status_code=400, detail='Invalid host header')


def refuse_other_sites(connection: HTTPConnection) -> None:
    """The page opens its live connection to localhost, which is another site to a page opened under 127.0.0.1; a
    browser always names the origin of such a connection."""
    origin, live = connection.headers.get('origin'), connection.scope['type'] == 'websocket'
    if (not live and connection.headers.get('sec-fetch-site', 'none') not in ('none', 'same-origin')
            or origin is not None and host_name(urlsplit(origin).netloc) not in allowed_hosts()):
        raise HTTPException(status_code=403, detail='only a page of this service may do this')


PRIVATE = [Depends(exposure_tripwire), Depends(trusted_host)]
OWN_PAGES_ONLY = [*PRIVATE, Depends(refuse_other_sites)]
