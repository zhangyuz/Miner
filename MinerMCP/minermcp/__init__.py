"""Read-only MCP server for Miner market data.

Run: uvicorn minermcp:create_app --factory --host 0.0.0.0 --port 8000 --workers 1
"""
from ._version import version
from .server import build_server, capabilities, create_app
from .settings import Settings

__all__ = ['version', 'build_server', 'capabilities', 'create_app', 'Settings']
