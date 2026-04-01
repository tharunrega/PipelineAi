"""
main.py — FastAPI application factory and entry point.

This file is deliberately thin. Its only responsibilities are:
  1. Create the FastAPI application instance with metadata.
  2. Register middleware (CORS, error handling).
  3. Mount routers.
  4. Define the health-check endpoint.

All business logic lives in the service layer (integrations/*.py).
All route definitions live in routers/integrations.py.
All configuration comes from core/config.py.

To run locally:
    cd backend
    uvicorn main:app --reload --port 8000

Design pattern: Application Factory — the `app` object is constructed via a
series of declarative registrations rather than inline logic. This makes it
trivial to create a test instance with different settings (e.g., override
ALLOWED_ORIGINS in tests without touching environment variables).
"""

import os

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from loguru import logger
from pydantic import ValidationError

from core.config import settings
from core.exceptions import PipelineBaseError
from core.logging import configure_logging
from middleware.error_handler import pipeline_exception_handler
from routers.integrations import router as integrations_router

# ── Logging ────────────────────────────────────────────────────────────────────
# Configure structured logging as early as possible so that any import-time
# errors from configuration validation are captured.
configure_logging(log_level=os.environ.get("LOG_LEVEL", "INFO"))

# ── Application Instance ───────────────────────────────────────────────────────

app = FastAPI(
    title="Pipeline Integration API",
    description=(
        "Unified OAuth2 integration platform that connects Airtable, Notion, "
        "and HubSpot and surfaces their data as normalized IntegrationItem objects "
        "for downstream automation pipeline nodes."
    ),
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

# ── Middleware ─────────────────────────────────────────────────────────────────

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Exception Handlers ─────────────────────────────────────────────────────────
# Register the global error handler for all PipelineBaseError subclasses and
# any unhandled exceptions. This keeps route handlers clean — they never
# need try/except blocks.

app.add_exception_handler(PipelineBaseError, pipeline_exception_handler)
app.add_exception_handler(ValidationError, pipeline_exception_handler)
app.add_exception_handler(Exception, pipeline_exception_handler)

# ── Routers ────────────────────────────────────────────────────────────────────

app.include_router(integrations_router)

# ── Health Check ───────────────────────────────────────────────────────────────

@app.get("/", tags=["health"], summary="Health check")
async def health_check() -> dict:
    """
    Lightweight liveness probe for load balancers and orchestrators.

    Returns a static response — if this endpoint is reachable, the application
    process is alive and the event loop is processing requests.
    """
    logger.debug("Health check requested")
    return {"status": "ok", "service": "pipeline-integration-api"}
