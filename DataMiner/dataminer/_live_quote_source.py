from threading import Event, Thread
from typing import Any, Callable, Optional

from detonator import get_logger
from yfinance import WebSocket

RETRY_S = 5


class LiveQuoteSource(Thread):
    """Reads Yahoo's live quotes of the followed symbols and connects again until it is stopped."""

    def __init__(self, handle_quote: Callable[[dict[str, Any]], None], symbols: set[str]):
        super().__init__(daemon=True)
        self.logger = get_logger(__name__)
        self.handle_quote, self.symbols = handle_quote, symbols
        self.socket: Optional[WebSocket] = None
        self.stopped = Event()

    def run(self) -> None:
        while not self.stopped.is_set():
            try:
                self._read(WebSocket(verbose=False))
            except Exception as error:
                self.logger.error('The live quotes broke off: %s', error)
            self.stopped.wait(RETRY_S)

    def _read(self, socket: WebSocket) -> None:
        try:
            socket.subscribe(list(self.symbols))
            self.socket = socket
            socket.subscribe(list(self.symbols))  # again, for what was followed while the first call connected
            if not self.stopped.is_set():
                socket.listen(self.handle_quote)
        finally:
            self.socket = None
            socket.close()

    def follow(self, symbols: set[str]) -> None:
        before, self.symbols = self.symbols, symbols
        try:
            if self.socket and symbols - before:
                self.socket.subscribe(list(symbols - before))
            if self.socket and before - symbols:
                self.socket.unsubscribe(list(before - symbols))
        except Exception as error:
            self.logger.error('Asked again with the next connection: %s', error)

    def stop(self) -> None:
        """Returns at once, although to close waits for Yahoo's answer."""
        self.stopped.set()
        if socket := self.socket:
            Thread(target=socket.close, daemon=True).start()
