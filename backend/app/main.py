import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.app.api.commerce import commerce_error_handler
from backend.app.api.commerce import router as commerce_router
from backend.app.api.genie import router as genie_router
from backend.app.api.orders import router as orders_router
from backend.app.api.routes import router
from backend.app.mcp_server.middleware import BearerAuthMiddleware
from backend.app.mcp_server.runtime import runtime as mcp_runtime
from backend.app.mcp_server.server import mcp_holder
from backend.app.services.errors import CommerceError

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    mcp_server = mcp_holder.configure()
    try:
        async with mcp_server.session_manager.run():
            yield
    finally:
        mcp_holder.clear()


app = FastAPI(title="Twiggy Genie API", lifespan=lifespan)
app.add_exception_handler(CommerceError, commerce_error_handler)
app.include_router(router)
app.include_router(commerce_router)
app.include_router(orders_router)
app.include_router(genie_router)

# Root mount after all normal FastAPI routes preserves the SDK's exact /mcp path.
app.mount("/", mcp_holder)
app.add_middleware(BearerAuthMiddleware, runtime=mcp_runtime)
