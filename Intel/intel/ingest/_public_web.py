"""Addresses here come from strangers: only the public web is asked, and an address is checked where it is called."""
from __future__ import annotations

import ipaddress
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urljoin, urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

from intel.fetch import body_chunks, read_body
from intel.ingest._downloads import Refused
from intel.ingest._robots import ROBOT

USER_AGENT = f'{ROBOT}/1.0'
WEB_PORTS = (80, 443)
TIMEOUT_S = 10.0
DEADLINE_S = 30.0
MAX_REDIRECTS = 5
MAX_PAGE_BYTES = 3_000_000


class Page(NamedTuple):
    url: str
    content_type: str
    body: bytes


def public_address(host: str, port: int) -> str:
    if port not in WEB_PORTS:
        raise Refused(f'port {port} is not used')
    found = [address[0] for *_, address in socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)]
    for address in map(ipaddress.ip_address, found):
        if not address.is_global or address.is_multicast:
            raise Refused(f'{host} is not a public address')
    return found[0]


@contextmanager
def _hung_up_after(seconds: float, sock: socket.socket) -> Iterator[None]:
    """The time limit of a socket starts anew with every byte; an answer that drips in would never reach it."""
    late = threading.Event()

    def hang_up() -> None:
        late.set()
        with suppress(OSError):
            socket.socket.shutdown(sock, socket.SHUT_RDWR)
    watchdog = threading.Timer(seconds, hang_up)
    watchdog.start()
    try:
        yield
    finally:
        watchdog.cancel()
        watchdog.join()
        if late.is_set():
            raise TimeoutError('the answer came too slowly')


class _ToPublicAddress:
    def _new_conn(self) -> socket.socket:
        return socket.create_connection((public_address(self.host, self.port), self.port), self.timeout)

    def getresponse(self):
        sock = self.sock
        with _hung_up_after(TIMEOUT_S, sock):
            response = super().getresponse()
        response.sock = sock
        return response


class _HttpConnection(_ToPublicAddress, HTTPConnection):
    pass


class _HttpsConnection(_ToPublicAddress, HTTPSConnection):
    pass


class _HttpPool(HTTPConnectionPool):
    ConnectionCls = _HttpConnection


class _HttpsPool(HTTPSConnectionPool):
    ConnectionCls = _HttpsConnection


class _PublicAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs) -> None:
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {'http': _HttpPool, 'https': _HttpsPool}


class _Session(requests.Session):
    def resolve_redirects(self, *_args, **_kwargs) -> Iterator[requests.Response]:
        """requests would read the whole body of a redirect here, even with ``allow_redirects=False``."""
        return iter(())


def _session() -> requests.Session:
    session = _Session()
    session.trust_env = False
    session.headers['User-Agent'] = USER_AGENT
    for scheme in ('http://', 'https://'):
        session.mount(scheme, _PublicAdapter())
    return session


def _as_sent(url: str) -> str:
    """requests cleans an address twice until it is sent: the first time decodes ``%2e%2e``, the second removes it."""
    try:
        for _ in range(2):
            url = requests.Request('GET', url).prepare().url
    except ValueError:
        raise Refused('not a web address') from None
    return url


@contextmanager
def _answer(url: str, check: Callable[[str], None], deadline: float) -> Iterator[tuple[str, requests.Response]]:
    with _session() as session:
        for _ in range(MAX_REDIRECTS + 1):
            url = _as_sent(url)
            if urlsplit(url).scheme not in ('http', 'https'):
                raise Refused('not a web address')
            if time.monotonic() > deadline:
                raise TimeoutError('too slow')
            check(url)
            with session.get(url, timeout=TIMEOUT_S, stream=True, allow_redirects=False) as response:
                if not response.is_redirect:
                    response.raise_for_status()
                    with _hung_up_after(deadline - time.monotonic(), response.raw.sock):
                        yield url, response
                    return
                url = urljoin(url, session.get_redirect_target(response))
    raise Refused('too many redirects')


def fetch_public(url: str, check: Callable[[str], None] = lambda url: None, max_bytes: int = MAX_PAGE_BYTES) -> Page:
    deadline = time.monotonic() + DEADLINE_S
    with _answer(url, check, deadline) as (url, response):
        kind = response.headers.get('Content-Type', '').split(';')[0].strip().lower()
        return Page(url, kind, read_body(response, deadline, max_bytes))


def save_public(url: str, path: Path, max_bytes: int, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    with _answer(url, lambda url: None, deadline) as (_, response), path.open('wb') as file:
        for chunk in body_chunks(response, deadline, max_bytes):
            file.write(chunk)
