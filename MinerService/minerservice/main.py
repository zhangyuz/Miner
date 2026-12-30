from contextlib import asynccontextmanager

from detonator import is_prod
from fastapi import FastAPI, WebSocket

from ._cors import CorsOutsidePrivatePaths
from .api.v1 import api_v1_router
from .api.v1._own_pages import OWN_PAGES_ONLY
from .api.v1.intel import MOUNT_PATH as INTEL_PATH
from .services.vegas_tunnel_integration import VegasTunnelIntegration
from .ws.connection_manager import get_websocket_manager
from .ws.session import Session


@asynccontextmanager
async def lifespan(_: FastAPI):
    manager = get_websocket_manager()
    await manager.startup()
    vegas_tunnel = VegasTunnelIntegration() if is_prod() else None
    if vegas_tunnel:
        vegas_tunnel.start()
    yield
    if vegas_tunnel:
        vegas_tunnel.stop()
    await manager.shutdown()


app = FastAPI(lifespan=lifespan)

app.add_middleware(
    CorsOutsidePrivatePaths,
    private_prefixes=(INTEL_PATH,),
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_v1_router)


@app.websocket("/ws/{client_id}", dependencies=OWN_PAGES_ONLY)
async def websocket_endpoint(websocket: WebSocket, client_id: str):
    await Session(websocket, client_id, get_websocket_manager()).run()
