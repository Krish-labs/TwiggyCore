import logging

from fastapi import FastAPI

from backend.app.api.routes import router

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
app = FastAPI(title="Twiggy Genie API")
app.include_router(router)
