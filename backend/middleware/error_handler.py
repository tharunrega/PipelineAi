"""
middleware/error_handler.py — Global exception handling middleware.

Centralizing error handling here means:
  - Route handlers never catch exceptions themselves — they just let them
    propagate and this layer translates them into safe HTTP responses.
  - No stack traces or internal details are ever returned to clients.
  - Every error is logged with full context before the sanitized response
    is sent, so ops teams have everything they need without client exposure.

Design pattern: Middleware / Chain of Responsibility — exceptions bubble up
through FastAPI's middleware stack and land here for uniform handling.
"""

from fastapi import Request
from fastapi.responses import JSONResponse
from loguru import logger
from pydantic import ValidationError

from core.exceptions import PipelineBaseError


async def pipeline_exception_handler(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """
    Catch-all exception handler registered on the FastAPI application.

    Handles two categories of errors:
      1. PipelineBaseError subclasses — known application errors with a
         predetermined HTTP status code and a safe, client-facing message.
      2. Everything else — unexpected errors logged at ERROR severity and
         returned as a generic 500 so internals are never exposed.

    Args:
        request: The incoming request (used for logging path context).
        exc:     The raised exception.

    Returns:
        A JSONResponse with a sanitized error payload.
    """
    if isinstance(exc, PipelineBaseError):
        logger.warning(
            "Application error | path={} status={} message={}",
            request.url.path,
            exc.status_code,
            exc.message,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": exc.message,
                "path": str(request.url.path),
            },
        )

    # Pydantic ValidationError raised inside route handlers (e.g., when
    # constructing DTO models from Form fields) — return as 422.
    if isinstance(exc, ValidationError):
        field_errors = [
            {"field": ".".join(str(loc) for loc in err["loc"]), "message": err["msg"]}
            for err in exc.errors()
        ]
        logger.warning(
            "Validation error | path={} errors={}",
            request.url.path,
            field_errors,
        )
        return JSONResponse(
            status_code=422,
            content={
                "error": "Request validation failed.",
                "details": field_errors,
                "path": str(request.url.path),
            },
        )

    # Unhandled / unexpected exception — log the full traceback for ops,
    # but return a generic message so no internal details leak to callers.
    logger.exception(
        "Unhandled exception | path={} method={}",
        request.url.path,
        request.method,
    )
    return JSONResponse(
        status_code=500,
        content={
            "error": "An unexpected internal error occurred. Please try again later.",
            "path": str(request.url.path),
        },
    )
