import logging

from fastapi import FastAPI

from backend.app.api.commerce import commerce_error_handler
from backend.app.api.commerce import router as commerce_router
from backend.app.api.orders import router as orders_router
from backend.app.api.routes import router
from backend.app.services.errors import CommerceError

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
app = FastAPI(title="Twiggy Genie API")
app.add_exception_handler(CommerceError, commerce_error_handler)
app.include_router(router)
app.include_router(commerce_router)
app.include_router(orders_router)
