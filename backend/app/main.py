import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import Match, Route
from starlette.staticfiles import StaticFiles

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

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


class SPAFallbackRoute(Route):
    """Match frontend GETs without consuming backend-owned URL spaces."""

    def matches(self, scope):
        if scope["type"] == "http":
            path = scope.get("path", "")
            reserved = (
                path == "/mcp"
                or path.startswith("/mcp/")
                or path == "/api"
                or path.startswith("/api/")
                or path == "/health"
                or path.startswith("/health/")
                or path == "/docs"
                or path.startswith("/docs/")
                or path == "/openapi.json"
                or path == "/redoc"
                or path.startswith("/redoc/")
            )
            if reserved:
                return Match.NONE, {}
        return super().matches(scope)


async def serve_frontend(request):
    """Serve built files and client routes; unknown reserved backend paths keep routing."""
    path = request.path_params.get("path", "")
    static_files = StaticFiles(directory=FRONTEND_DIST, check_dir=False)
    try:
        result = await static_files.get_response(path, request.scope)
    except RuntimeError:
        return Response(status_code=404)
    except StarletteHTTPException as exc:
        if exc.status_code != 404:
            raise
        result = Response(status_code=404)

    if result.status_code != 404:
        return result
    if Path(path).suffix:
        return Response(status_code=404)
    index = FRONTEND_DIST / "index.html"
    if not index.is_file():
        return Response(status_code=404)
    return FileResponse(index, media_type="text/html")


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

# Existing API routes above take precedence. The guarded fallback serves the SPA
# only for unmatched, non-backend GET paths. The MCP SDK mount remains last so
# /mcp (including GET-based streamable sessions) continues to reach the SDK.
app.router.routes.append(
    SPAFallbackRoute(
        "/{path:path}", endpoint=serve_frontend, methods=["GET"], include_in_schema=False
    )
)

# Root mount after all normal FastAPI routes preserves the SDK's exact /mcp path.
app.mount("/", mcp_holder)
app.add_middleware(BearerAuthMiddleware, runtime=mcp_runtime)
