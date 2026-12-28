"""CORS for the public endpoints only: private paths answer without any CORS header."""
from fastapi.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send


class CorsOutsidePrivatePaths:
    """``CORSMiddleware`` for every path except those under ``private_prefixes``, so a web page on
    another origin can still read the public market data but never a private answer."""

    def __init__(self, app: ASGIApp, private_prefixes: tuple[str, ...], **cors_options) -> None:
        self._app = app
        self._cors = CORSMiddleware(app, **cors_options)
        self._private = private_prefixes

    def _is_private(self, path: str) -> bool:
        return any(path == prefix or path.startswith(prefix + '/') for prefix in self._private)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] == 'http' and self._is_private(scope['path']):
            await self._app(scope, receive, send)
        else:
            await self._cors(scope, receive, send)
